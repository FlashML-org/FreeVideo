"""Canvas documents: one SQLite file, changed only by operations against the revision the caller read.

A canvas stores where cards sit and how they connect; what a card shows lives in the object it points to
(a job and its versions, a cast card, a work). Every change is a list of operations sent with the revision it
was based on and an idempotency key: all of them apply and the revision goes up by one, or nothing changes.
A stale revision is refused with the current one, so the later writer redoes its change on the new state; the
same key sent again returns the first answer. The page, the built-in director and agents use the same path.

Each applied change keeps the values it replaced, which is what undo puts back. Snapshots of the whole
document are kept every few minutes while it changes, plus one a day. Removed cards wait in the document's
trash for 30 days. The file is opened in WAL mode: a process killed mid-write leaves the last committed
revision intact.
"""
from __future__ import annotations

import contextvars
from copy import deepcopy
import functools
import hashlib
import json
import math
from pathlib import Path
import re
import os
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time

from . import canvas_origin, canvas_prompts, shared_file
from .geometry import LONGEST_SIDE

SCHEMA_VERSION = 1
# 'skill' is a writing style for the prompt enhance cards it is linked into (settings.skill: the one of the user's list it is).
# 'join' joins the videos linked into it ('clip' links, in their order) into one new video (video_concat).
# 'agent' shows the assistant that is connected; a node that asks one takes it from there (a 'reference' link). It makes nothing itself.
CARD_TYPES = ('shot', 'image', 'cast', 'media', 'text', 'script', 'segment', 'skill', 'agent', 'lora', 'enhance', 'join')
# A plugin's own kind of card, "<plugin>.<name>" (internal; app/src/plugins/api.ts cards.type): kept as it is, whether
# or not the plugin is installed; nothing here runs it.
PLUGIN_TYPE = re.compile(r'(?:[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,38}/)?[a-z0-9][a-z0-9-]{0,63}\.[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')
# Each use names the request field the link fills (schema.py): references, first, last, middle, continue_from,
# prompt, the sound items of references, refine_from, and the clips of an assembly.
# 'lora' brings a LoRA card's file, strength and trigger words into the card it enters (C20).
# 'frame' only says where a picture came from (a frame kept from a video): it feeds nothing, so it is not GENERATING.
LINK_USES = ('reference', 'first', 'last', 'middle', 'continue', 'prompt', 'shared', 'sound', 'refine', 'clip', 'frame', 'lora', 'skill')
# Uses that make the target from the source: following them must never lead back to where it started.
GENERATING = ('first', 'last', 'middle', 'continue', 'refine', 'reference', 'sound', 'prompt', 'shared', 'lora')
LINK_FIELDS = ('use', 'order', 'at', 'mode', 'voice_only', 'enabled', 'depth', 'lines', 'sound', 'range', 'mask', 'mask_of',
               'start', 'early_steps')
# A refine link's mask: a PNG in ComfyUI's input folder (the name an upload answered), white where the picture is drawn
# again. A relative name, never one that climbs out of the folder. mask_of: the reference of the picture it was drawn on,
# for the page to say when the source shows another one since; never read by generation.
MASK = re.compile(r'^(?!.*(?:^|/)\.\.?(?:/|$))[A-Za-z0-9_][A-Za-z0-9._ /-]{0,254}\.png$', re.IGNORECASE)
MAX_SAMPLE = 2 ** 40
# natural: an imported picture's or video's own width and height in pixels, for the size the page draws its card at
# (core/cardBox); set when the card is added, and again when a picture the person edited becomes the card's current
# version (Edit image on the canvas, grow/tools); never read by generation (settings are what a run sends).
NATURAL_MAX = 65536                                      # a file's side in pixels, at most
# fit: a plugin's card as tall as what it shows ({h}: FIT_LEAST to FIT_MOST, core/cardBox), written by the page that draws
# it with a fit operation alone: a change of layout, not of the canvas (not undone, ends no redo; apply).
FIT_LEAST, FIT_MOST = 180, 900
CARD_FIELDS = ('rect', 'z', 'title', 'text', 'locked', 'current', 'settings', 'ref', 'versions', 'legacy', 'natural', 'fit')
UPDATABLE = ('rect', 'z', 'title', 'text', 'locked', 'current', 'settings', 'ref', 'versions', 'natural')
# A version is {id, ref} and may carry a review mark: picked or rejected (no field = not marked).
VERSION_FIELDS = ('id', 'ref', 'flag')
VERSION_FLAGS = ('pick', 'reject')
MAX_REF = 300
# What a plugin node's card ("<plugin>.node-<name>") made last: settings.outputs ({output: a reference, a list of them,
# {text}: words that begin "image: a man" are no file, or {file}: a GIF, to look at and save, never linked on}) and settings.made ({output: [the cards those came down as]}). Only the engine writes them, with a results
# operation; settings sent by anyone else keep what the canvas holds, and undo and redo pass them by. (A made that is a
# list is the page's own note of an earlier interface, settings like any other.)
# settings.ran, {job, at}: the run they are from and when it ended, so an earlier one never takes their place.
# settings.running, {jobs}: the runs of the last press that no version can stand for (words, a file, a list), first to start
# first. Each goes as its results come; one that failed or was cancelled stays, to be said on the card, until the next press.
# settings.earlier, {runs: [outputs, ...]}: what the runs before the last one gave, of those that gave more than the version the
# card has of them, so a card put back to an earlier version gives what that run made beside it (canvas_nodes.run_shown).
RESULTS = ('outputs', 'made', 'ran', 'running', 'earlier')
# settings.from_plugin, {plugin, words}: on a text card a plugin node's words came down as, which plugin wrote them and
# their digest (words_mark). While the card's text has that digest the words are the plugin's; once a person changes them
# they are the person's. Only the engine writes it, with a results operation: an update leaves it as it is, a copy takes
# it along, and an undo brings it back with the text. What a plugin's page writes on any card (an update or a new card
# whose operation says `wrote`: the plugin's id, put there by the page around it) is noted here as well, on every kind of
# card: {also: {digest: plugin}} for its title, the words in its settings and the names there that are more than a plain
# name, {all: plugin} once they are too many to note one by one. On a plugin's own card only the title is noted: the rest
# is the plugin's anyway. The whole of a text a plugin wrote in is the plugin's, a few words added to the person's too. A person's
# change makes the whole of it the person's again: that much a plugin can still pass on. How a prompt names what is linked
# to its card is no such change, the page writes that by itself as links come and go (_named_since).
FROM_PLUGIN = 'from_plugin'
WROTE_MOST = 200
PLUGIN_ID = re.compile(r'(?:[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,38}/)?[a-z0-9][a-z0-9-]{0,63}')
_WORD = r'(?:[A-Z]?[a-z0-9]{1,14}|[A-Z0-9]{1,14})'
SETTING_NAME = re.compile(r'%s(?:[_.:/-]%s|[A-Z][a-z0-9]{1,14})?|[0-9a-f]{32,64}' % (_WORD, _WORD))
# What the page writes into a prompt by itself: what stands where the name of something linked stood (web/reference_words.js,
# every language), and the number something linked goes by with the word before it (app/src/studio/media/numbers.ts).
PLACEHOLDER = (r'\[(?:Referenz entfernt|Removed reference|Referencia eliminada|Référence supprimée|Referensi dihapus|Riferimento rimosso|Usunięta referencja|Referência removida'
               r'|Опорный материал удален|Kaldırılan referans|Опорний файл вилучено|素材已移除)\]'
               r'|\[(?:Ausgeschaltet|Turned off|Desactivado|Désactivé|Dinonaktifkan|Disattivato|Wyłączono|Desativado|Отключено|Kapatıldı|Вимкнено|已关闭|已關閉)\s?[:：][^\[\]\n]*\]')
_HAN = '图片|圖片|照片|图|圖|视频|視頻|影片|音频|音頻|音訊'
_LETTERS = ('images?|pictures?|photos?|bild(?:er)?|imagen|imágenes|imagem|imagens|immagin[ei]|obraz(?:y|u|ie|em|ów|om|ach|ami)?|zdjęci(?:e|a|u|em|om|ach|ami)|zdjęć|gambar|görsel|resim|изображени[еяюий]|изображением'
            '|картинк[аеиу]|картинок|зображенн[яіюи]|зображенням|зображень|videos?|vídeos?|wideo|audios?')
NUMBERED = (r'<(?:Picture|Video|Audio) \d+>|第\s*(?:\d+|[一二三四五六七八九十])\s*[张張幅]\s*(?:参考|參考)?(?:图片|圖片|图|圖|照片)'
            r'|@?(?:%s|(?<![^\W\d_])(?:%s))(?=[ \t\u00a0]*#?(?:\d|[一二三四五六七八九十]))|#?\d+|[一二三四五六七八九十]' % (_HAN, _LETTERS))
RESULT_REF = re.compile(r'(?:work|image|input):(?!/|[A-Za-z]:)[^\\\x00-\x1f]+')   # never a path from a drive's top
# A file a node kept that no card can take (plugin_node_queue.kept_file serves it): <plugin-files>/<day>/<id>/<name>.
KEPT_FILE = re.compile(r'plugin-files(?:/(?!\.)[^/\\:\x00-\x1f]+){3}')
RESULT_NAME = re.compile(r'[A-Za-z0-9_.-]{1,64}')
RESULT_PORTS, RESULT_EACH, RESULT_TEXT = 100, 1000, 1024 * 1024      # as plugin_host.LIMITS says of a node: ports, made_per_port, words
EARLIER_MOST = 32       # of the runs before the last one, the newest
LANGUAGE, SAID_MOST, SAID_TEXT = re.compile(r'[a-z]{2,3}(-[A-Za-z0-9]{2,8})*'), 24, 2000
ID = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
KEY = re.compile(r'^[A-Za-z0-9_.:-]{1,128}$')
# A canvas holds any number of cards, links, groups and annotations, with text, titles and versions of any length. The
# one bound is the database's own: the most bytes SQLite stores in one value (a canvas is one stored value).
STORED_MOST = 1_000_000_000
# Annotations: free text, shapes and arrows drawn on the canvas beside its cards. They are not cards: no ports, versions,
# runs, groups or recently removed list. A text or a shape sits in a rect; an arrow runs between two points of the canvas.
NOTE_KINDS = ('text', 'shape', 'arrow')
NOTE_FIELDS = ('kind', 'rect', 'p1', 'p2', 'z', 'text', 'color', 'size', 'shape', 'locked')
NOTE_UPDATABLE = ('rect', 'p1', 'p2', 'z', 'text', 'color', 'size', 'shape', 'locked')
NOTE_COLORS = ('ink', 'red', 'orange', 'yellow', 'green', 'blue', 'purple', 'pink', 'gray')   # palette names: the page picks the tones
NOTE_TEXT_MIN = (96, 48)         # a text's smallest width and height; a smaller rect is made this size
NOTE_SIZES = ('s', 'm', 'l')
NOTE_SHAPES = ('rect', 'ellipse')
GROUP_NOTE_MAX = 4000            # characters over a group's cards: its workflow in a sentence, and how it is used
GROUP_NOTE_FROM = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]{0,63}/[a-z0-9][a-z0-9-]{0,63}/[0-9]{1,3}')
COORDINATE = 1e7
WRITTEN_OVER = 1                # the file's user_version once write_over_earlier went through it
KEEP_OPERATIONS = 2000          # per canvas; a client further behind than this reloads the whole document
SNAPSHOT_EVERY = 300            # seconds between automatic snapshots while the canvas changes
KEEP_AUTO_SNAPSHOTS = 48
KEEP_DAILY_DAYS = 30
TRASH_DAYS = 30
TITLE_MOST = 60   # characters of a canvas's name
OWN_NAME = ('showcase',)   # canvases the page names itself ("My works" in its language): no number for a default name
UNDO_DEPTH = 200


# The person's sentence an assistant is working on, '<conversation>.<message number>', while it changes a canvas for it
# (agent/canvas.py sets it): every change made meanwhile, and the versions its runs add, belong to that sentence, which
# undo_turn takes back as one step. None for a person's own changes.
TURN = contextvars.ContextVar('freevideo_canvas_turn', default=None)
TURN_NAME = re.compile(r'^[A-Za-z0-9_-]{1,64}\.[0-9]{1,12}$')
# A finished job's version becoming its saved work: nobody's change, whoever's request happened to write it down.
ENHANCED_KEY = 'server.enhance.'    # + its job: a finished rewrite's words put on their prompt enhance card
SAVED_KEY = 'server.job.'


class CanvasError(Exception):
    """code: not_found, stale_revision, invalid, idempotency_conflict, too_large, nothing_to_undo, undo_blocked,
    link_refused (with reason unknown_card, self_link or cycle), in_use (`cards`: those the person has in hand)."""

    def __init__(self, code, message='', *, path=None, revision=None, reason=None, dropped=None):
        super().__init__(message or code)
        self.code, self.message, self.path, self.revision, self.reason = code, message or code, path, revision, reason
        self.dropped = dropped

    def view(self):
        value = dict(error=self.code, message=self.message)
        for name in ('reason', 'path', 'revision', 'dropped'):
            if getattr(self, name) is not None:
                value[name] = getattr(self, name)
        return value


def _refused(reason, path):
    messages = dict(unknown_card='The link names a card that is not on this canvas.',
                    self_link='A link joins two different cards.',
                    cycle='This link would make a card depend on itself.')
    return CanvasError('link_refused', messages[reason], path=path, reason=reason)


def _invalid(path, message):
    return CanvasError('invalid', message, path=path)


def _gone(path, message):
    """An invalid change because what it names is not there (removed elsewhere meanwhile): the page says so."""
    return CanvasError('invalid', message, path=path, reason='gone')


def _dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _stored(document):
    """The canvas as the database keeps it, refused whole when the database cannot hold it."""
    text = _dumps(document)
    # A character is at most four bytes, so only a canvas that could be too large is encoded a second time to count.
    if len(text) > STORED_MOST // 4 and len(text.encode()) > STORED_MOST:
        raise CanvasError('too_large', 'The canvas is larger than the database can store (1 GB).')
    return text


def _digest(value):
    # The request as sent, NaN included: what it holds is checked afterwards, with the path of the bad value.
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode()).hexdigest()


AREAS = ('cards', 'links', 'trash', 'trash_versions', 'notes')   # objects keyed by id; a patch replaces one entry
WHOLE = ('segments', 'settings')                          # replaced as a whole by a patch (its id is null)
SETTINGS = {'autonomy': 4096}                             # canvas settings and the most bytes each may hold


def empty_document():
    return dict(schema_version=SCHEMA_VERSION, cards={}, links={}, segments=[], trash={}, trash_versions={}, notes={}, settings={})


def wire(document):
    """The document as the page reads it: cards, links and recently removed cards and versions as lists, in the order
    added. A removed version's key is '<card>/<version>'. Annotations (notes) are listed only when the canvas has some,
    so a canvas without any reads exactly as it did before they existed."""
    value = dict(schema_version=document['schema_version'], cards=list(document['cards'].values()),
                 links=list(document['links'].values()), segments=document['segments'], settings=document['settings'],
                 trash=[dict({k: v for k, v in kept.items() if k != 'words'}, id=identity) for identity, kept in document['trash'].items()],
                 trash_versions=[dict(id=identity, **kept) for identity, kept in document['trash_versions'].items()])
    if document.get('notes'):
        value['notes'] = list(document['notes'].values())
    return value


def _from_upload(document, link):
    """Whether a link extends a video uploaded from the computer. Only a video FreeVideo made can be extended."""
    source = document['cards'].get(link['from']['card'])
    if link['use'] != 'continue' or source is None or source['type'] not in ('shot', 'media'):
        return False
    shown = next((item for item in source.get('versions') or () if item['id'] == source.get('current')), source)
    return str(shown.get('ref') or '').startswith('input:')


def _started(document, link):
    """That link as a start from the video's last frame, off when the shot has another first frame."""
    taken = any(other['use'] == 'first' and other.get('enabled') is not False and other['id'] != link['id']
                and other['to']['card'] == link['to']['card'] for other in document['links'].values())
    return dict(link, use='first', to=dict(link['to'], port='first'), **(dict(enabled=False) if taken else {}))


def as_used(document):
    """The document as it is read: a link stored before uploads stopped being extended is read as _started. What is
    stored stays, so undo and the log still fit it."""
    old = [link for link in document['links'].values() if _from_upload(document, link)]
    if old:
        document = dict(document, links=dict(document['links']))
        for link in old:
            document['links'][link['id']] = _started(document, link)
    return document


def is_node(card):
    return isinstance(card, dict) and '.node-' in str(card.get('type') or '')


def results(card):
    """What a plugin node's card made last ({outputs, made}, those it has); {} for any other card."""
    settings = card.get('settings') if is_node(card) else None
    return {name: settings[name] for name in RESULTS if isinstance(settings.get(name), dict)} if isinstance(settings, dict) else {}


def running_jobs(card):
    """The jobs a plugin node's card shows without a version of its own for them (settings.running), first to start first."""
    jobs = results(card).get('running', {}).get('jobs')
    return [job for job in jobs if isinstance(job, str)] if isinstance(jobs, list) else []


def earlier_runs(card):
    """What the runs before a plugin node's card's last one gave (settings.earlier), in the order of their versions."""
    runs = results(card).get('earlier', {}).get('runs')
    return [run for run in runs if isinstance(run, dict)] if isinstance(runs, list) else []


def _with_results(card, settings, kept):
    """`settings` for a plugin node's card with the results `kept` in place of any they bring; other cards' as they are."""
    if not is_node(card):
        return settings
    own = {name: value for name, value in (settings or {}).items() if name not in ('outputs', 'ran', 'running', 'earlier') and not (name == 'made' and isinstance(value, dict))}
    return dict(own, **deepcopy(kept)) if own or kept or settings is not None else None


def words_mark(text):
    """The digest from_plugin keeps of a plugin's words, the space around them aside."""
    return hashlib.sha256(text.strip().encode('utf-8', 'surrogatepass')).hexdigest()[:32]


def _with_mark(settings, held):
    """A card's new `settings` with the from_plugin the card `held` had, and none when it had none."""
    kept = (held.get('settings') or {}).get(FROM_PLUGIN)
    if kept is None and FROM_PLUGIN not in (settings or {}):
        return settings
    return dict({name: value for name, value in (settings or {}).items() if name != FROM_PLUGIN}, **({} if kept is None else {FROM_PLUGIN: deepcopy(kept)}))


def texts_on(card):
    """Every text on a card that is not a text card's own words: its title, its settings' values, what its node made aside."""
    def within(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for one in value.values():
                yield from within(one)
        elif isinstance(value, list):
            for one in value:
                yield from within(one)
    yield from within([card.get('title'), None if card['type'] == 'text' else card.get('text')])
    yield from within({name: value for name, value in (card.get('settings') or {}).items()
                       if name != FROM_PLUGIN and not (is_node(card) and name in RESULTS)})


def is_own(card):
    """A card of a plugin's own kind that its page draws, not a node's."""
    return '.' in card['type'] and not is_node(card)


def odd_names(value):
    """Every name in a card's settings that could be a sentence: a plugin may use any (a scene's, a file's)."""
    if isinstance(value, dict):
        for name, one in value.items():
            if not SETTING_NAME.fullmatch(name):
                yield name
            yield from odd_names(one)
    elif isinstance(value, list):
        for one in value:
            yield from odd_names(one)


def _written_on(card):
    return {card.get('title') or ''} if is_own(card) else {*texts_on(card), *odd_names(card.get('settings'))}


def _sound(settings):
    """`settings` with a from_plugin from elsewhere (a file, another canvas) cut down to what the engine itself could have noted."""
    if not isinstance(settings, dict) or FROM_PLUGIN not in settings:
        return settings
    held, kept = settings[FROM_PLUGIN], {}
    if isinstance(held, dict):
        if isinstance(held.get('plugin'), str) and isinstance(held.get('words'), str):
            kept.update(plugin=held['plugin'], words=held['words'])
        also = {digest: one for digest, one in held['also'].items() if isinstance(one, str)} if isinstance(held.get('also'), dict) else {}
        kept.update({name: value for name, value in (('also', also), ('all', held.get('all'))) if value and isinstance(value, (str, dict))})
    return dict({name: value for name, value in settings.items() if name != FROM_PLUGIN}, **({FROM_PLUGIN: kept} if kept else {}))


def _prompts_on(card):
    """The texts of a card's settings that follow its links: its prompt, and the two it is chosen from (canvas_prompts)."""
    settings = card.get('settings') or {}
    by = settings.get('prompt_by') if isinstance(settings.get('prompt_by'), dict) else {}
    return {text for text in (settings.get('prompt'), by.get('ai'), by.get('own')) if isinstance(text, str) and text.strip()}


def _named_since(change, before, card):
    """`card` with the plugin's prompts and words still noted as the plugin's where all that differs since `before` is how
    they name what is linked: the page changes that by itself when a link is made, moved, switched or taken off."""
    mark = (card.get('settings') or {}).get(FROM_PLUGIN)
    if not isinstance(mark, dict):
        return card
    also, words = mark.get('also') if isinstance(mark.get('also'), dict) else {}, before.get('text') if before['type'] == 'text' else None
    had = _prompts_on(before)
    theirs = {text: also[words_mark(text)] for text in had if words_mark(text) in also}
    signed = isinstance(words, str) and words.strip() and mark.get('words') == words_mark(words)
    if not theirs and not signed:
        return card
    people = [one for one in (*change.document['cards'].values(), *change.before.values()) if isinstance(one, dict) and one.get('type') == 'cast']
    names = sorted({one['title'] for one in people if isinstance(one.get('title'), str) and one['title'].strip()}, key=len, reverse=True)
    named = re.compile('|'.join([PLACEHOLDER, *('@?' + re.escape(name) for name in names), NUMBERED]), re.I)
    bare = lambda text: ''.join(named.sub('', text).split())
    new, text = dict(mark), card.get('text')
    if signed and isinstance(text, str) and text.strip() and text != words and bare(text) == bare(words):
        new['words'] = words_mark(text)
    was = {bare(text): plugin for text, plugin in theirs.items()}
    found = {words_mark(text): was[bare(text)] for text in _prompts_on(card) - had if bare(text) in was}
    if found:
        new['also'] = dict(list({**also, **found}.items())[-WROTE_MOST:])
    return card if new == mark else dict(card, settings=dict(card['settings'], **{FROM_PLUGIN: new}))


def _by_plugin(operation, before, card, path):
    """`card` with what `operation` wrote on it noted as its plugin's (FROM_PLUGIN); `before`: the card as it was, or None."""
    plugin = operation.get('wrote')
    if plugin is None:
        return card
    if not isinstance(plugin, str) or not PLUGIN_ID.fullmatch(plugin):
        raise _invalid(path + '/wrote', "a plugin's id")
    mark = (_sound(card.get('settings')) or {}).get(FROM_PLUGIN) or {}
    if card['type'] == 'text' and (card.get('text') or '').strip() and card.get('text') != (before or {}).get('text'):
        mark.update(plugin=plugin, words=words_mark(card['text']))
    here, had = _written_on(card), _written_on(before) if before else set()
    new = {words_mark(text): plugin for text in here if text.strip() and text not in had}
    if new:
        also = {**{digest: one for digest, one in mark.get('also', {}).items() if digest not in new}, **new}
        if len(also) > WROTE_MOST:      # what is no longer on the card goes first
            still = {words_mark(text) for text in here}
            also = {digest: one for digest, one in also.items() if digest in still}
        if len(also) > WROTE_MOST:
            mark['all'] = plugin
        mark['also'] = dict(list(also.items())[-WROTE_MOST:])
    return dict(card, settings=dict(card.get('settings') or {}, **{FROM_PLUGIN: mark})) if mark else card


def _mark_words(change, node):
    """Write on each text card the words of `node`'s card came down as whose they are."""
    held = results(node)
    for port, made in held.get('made', {}).items():
        given = held.get('outputs', {}).get(port)
        words = given.get('text') if isinstance(given, dict) else None
        for identity in made if isinstance(words, str) else ():
            card = change.document['cards'].get(identity)
            # Which cards an output came down as is only what the canvas says, and a canvas may be someone else's.
            if card is not None and card['type'] == 'text' and (card.get('text') or '') == words:
                kept = (card.get('settings') or {}).get(FROM_PLUGIN)
                mark = dict(kept if isinstance(kept, dict) else {}, plugin=node['type'].partition('.')[0], words=words_mark(words))
                change.put('cards', identity, dict(card, settings=dict(card.get('settings') or {}, **{FROM_PLUGIN: mark})))


def _without_results(card):
    """A card as undo and redo compare it: what its node made is not something its author changed."""
    return dict(card, settings=_with_results(card, card.get('settings'), {}) or None) if is_node(card) else card


def _unmet(card):
    """The people of a script's shot who have no card of their own yet (canvas_script), or None."""
    shot = (card.get('settings') or {}).get('shot') if isinstance(card.get('settings'), dict) else None
    return shot.get('names') if isinstance(shot, dict) else None


def _with_unmet(card, names):
    """The card with these people noted so. They go as the library gets their cards, which is no change of what someone wrote:
    an undo of their words is not stopped by it, and leaves the note as it is now."""
    if _unmet(card) == names or not isinstance((card.get('settings') or {}).get('shot'), dict):
        return card
    shot = {key: value for key, value in card['settings']['shot'].items() if key != 'names'}
    return dict(card, settings=dict(card['settings'], shot=dict(shot, names=names) if names else shot))


def is_result_ref(value):
    return isinstance(value, str) and len(value) <= MAX_REF and bool(RESULT_REF.fullmatch(value)) and '..' not in value.split(':', 1)[1].split('/')


def is_kept_file(value):
    return isinstance(value, str) and len(value) <= MAX_REF and bool(KEPT_FILE.fullmatch(value))


def is_sentence(value):
    """A plugin's sentence in the languages it gives: {en, zh, ..., values?: {name: words or a number}},
    no longer in all than one text."""
    plain = lambda one: isinstance(one, str) and len(one) <= SAID_TEXT
    number = lambda one: type(one) in (int, float) and -1e20 < one < 1e20  # a 64-bit seed fits; a longer whole number may not become a float at all
    values = value.get('values', {}) if isinstance(value, dict) else None
    return isinstance(values, dict) and len(value) <= SAID_MOST and len(values) <= SAID_MOST \
        and all(isinstance(name, str) and RESULT_NAME.fullmatch(name) and (plain(one) or number(one)) for name, one in values.items()) \
        and all(name == 'values' or isinstance(name, str) and LANGUAGE.fullmatch(name) and plain(one) for name, one in value.items()) \
        and sum(len(one) for one in (*value.values(), *values.values()) if isinstance(one, str)) <= RESULT_TEXT


def _results(value, path, *, cards=None):
    """{outputs, made} checked. `cards`: an imported document's cards; what does not fit is then left out, not refused."""
    lenient, out = cards is not None, {}
    if not isinstance(value, dict):
        raise _invalid(path, 'the results {outputs, made}')
    words = lambda item: isinstance(item, dict) and 'text' in item and set(item) <= {'text', 'said'} and isinstance(item['text'], str) and len(item['text']) <= RESULT_TEXT and ('said' not in item or is_sentence(item['said']))
    kept = lambda item: isinstance(item, dict) and set(item) == {'file'} and is_kept_file(item['file'])
    fits = dict(outputs=lambda item: is_result_ref(item) or words(item) or kept(item) or isinstance(item, list) and len(item) <= RESULT_EACH and all(is_result_ref(one) for one in item),
                made=lambda item: isinstance(item, list) and len(item) <= RESULT_EACH
                and all(isinstance(one, str) and ID.match(one) and (not lenient or one in cards) for one in item))
    for name in RESULTS:
        held = value.get(name)
        if held is None or name in ('ran', 'running') and lenient:
            continue
        if name == 'ran':
            tries = held.get('tries') if isinstance(held, dict) else None      # of a run whose result was looked at: made so often, and none was as asked
            if not isinstance(held, dict) or set(held) - {'tries', 'unasked'} != {'job', 'at'} or not isinstance(held['job'], str) or not ID.match(held['job']) \
                    or 'tries' in held and (type(tries) is not int or not 1 < tries <= 99) or held.get('unasked', True) is not True:
                raise _invalid(f'{path}/ran', 'the run {job, at, tries?, unasked?}')
            out[name] = dict(job=held['job'], at=_number(held['at'], f'{path}/ran/at', 0, 1e12), **(dict(tries=tries) if tries else {}), **(dict(unasked=True) if 'unasked' in held else {}))
            continue
        if name == 'running':
            if not isinstance(held, dict) or set(held) != {'jobs'} or not isinstance(held['jobs'], list) or not 0 < len(held['jobs']) <= RESULT_EACH \
                    or not all(isinstance(one, str) and ID.match(one) for one in held['jobs']):
                raise _invalid(f'{path}/running', 'the runs {jobs}')
            out[name] = dict(jobs=list(held['jobs']))
            continue
        if name == 'earlier':
            runs = held.get('runs') if isinstance(held, dict) else None
            sound = [run for run in runs if isinstance(run, dict) and 0 < len(run) <= RESULT_PORTS
                     and all(isinstance(port, str) and RESULT_NAME.fullmatch(port) and fits['outputs'](item) for port, item in run.items())] if isinstance(runs, list) else []
            if not lenient and (set(held) != {'runs'} or not sound or sound != runs or len(runs) > EARLIER_MOST):
                raise _invalid(f'{path}/earlier', 'what earlier runs gave {runs}')
            if sound:
                out[name] = dict(runs=deepcopy(sound[-EARLIER_MOST:]))
            continue
        if not isinstance(held, dict) or not lenient and len(held) > RESULT_PORTS:
            if lenient:
                continue
            raise _invalid(f'{path}/{name}', f'at most {RESULT_PORTS} outputs by name')
        out[name] = {}
        for port, item in held.items():
            if lenient and name == 'made' and isinstance(item, list):
                item = [one for one in item if isinstance(one, str) and one in cards]
            if isinstance(port, str) and RESULT_NAME.fullmatch(port) and fits[name](item) and len(out[name]) < RESULT_PORTS:
                out[name][port] = deepcopy(item)
            elif not lenient:
                raise _invalid(f'{path}/{name}/{port}', 'a work:, image: or input: reference, a list of them, {text} or {file: a file a plugin kept}' if name == 'outputs' else 'ids of cards')
    return out


def refs(document):
    """Every object reference the document names, removed cards and versions and what a plugin node made included: what the
    object layer views."""
    found = set()

    def card(value):
        if value.get('ref'):
            found.add(value['ref'])
        for item in (item for run in (results(value).get('outputs', {}), *earlier_runs(value)) for item in run.values()):
            found.update(one for one in (item if isinstance(item, list) else [item]) if is_result_ref(one))
        found.update('job:' + job for job in running_jobs(value))
        found.update(version['ref'] for version in value.get('versions', ()) if version.get('ref'))
    for value in document['cards'].values():
        card(value)
    for kept in document['trash'].values():
        card(kept['card'])
    for kept in document['trash_versions'].values():
        if kept['version'].get('ref'):
            found.add(kept['version']['ref'])
    return found


def _words_naming(change, identity, links):
    """{words: [{to, text, links}]} of the cards a card being removed is linked into: their prompt and the text cards that
    give them one, as they are before the page puts "[Removed reference]" in them, with the links those number their media
    by, the ones of cards removed just before in the same change too. A card put back brings the words that named it back
    with these."""
    rows, cards = [], change.document['cards']
    for card in sorted({link['to']['card'] for link in links if link['from']['card'] == identity}):
        into = {**change.cut.get(card, {}), **{key: change.document['links'][key] for key in change.touching(card)}}
        into = {key: link for key, link in into.items() if link['to']['card'] == card}
        given = [cards[link['from']['card']].get('text') for link in into.values() if link['use'] in ('prompt', 'shared') and link['from']['card'] in cards]
        for text in ((cards[card].get('settings') or {}).get('prompt'), *given):
            if isinstance(text, str) and text.strip():
                rows.append(dict(to=card, text=text, links=sorted(into)))
    return dict(words=rows) if rows else {}


def deleted(document):
    """Recently removed cards and versions, newest first, with when each goes for good. `kept`: a card as it was, with its
    links and the words that named it (_words_naming)."""
    items = [dict(kind='card', card=identity, ref=kept['card'].get('ref'), deleted_at=kept['at'],
                  expires_at=kept['at'] + TRASH_DAYS * 86400, kept=dict(card=kept['card'], links=kept['links'], words=kept.get('words', [])))
             for identity, kept in document['trash'].items()]
    items += [dict(kind='version', card=kept['card'], version=kept['version']['id'], ref=kept['version'].get('ref'),
                   deleted_at=kept['at'], expires_at=kept['at'] + TRASH_DAYS * 86400) for kept in document['trash_versions'].values()]
    return sorted(items, key=lambda item: -item['deleted_at'])


# Fields a page or a test set builds for display (state, poster, summary); an import keeps only what a canvas stores.
SHOWN_ONLY = {'status', 'summary', 'poster', 'state', 'refs', 'portrait'}


def _stored_only(card):
    if not isinstance(card, dict):
        return card
    card = {name: value for name, value in card.items() if name not in SHOWN_ONLY}
    if isinstance(card.get('versions'), list):
        card['versions'] = [{k: v for k, v in item.items() if k in VERSION_FIELDS} if isinstance(item, dict) else item
                            for item in card['versions']]
    return card


# Validation -------------------------------------------------------------------------------------------------
def _identity(value, path):
    if not isinstance(value, str) or not ID.match(value):
        raise _invalid(path, 'an id of 1-64 letters, digits, - or _')
    return value


def _number(value, path, low=-COORDINATE, high=COORDINATE):
    # Every comparison with NaN is false, so the range check refuses NaN and both infinities too.
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise _invalid(path, f'a number from {low:g} to {high:g}')
    return value


def _rect(value, path):
    if not isinstance(value, dict) or set(value) != {'x', 'y', 'w', 'h'}:
        raise _invalid(path, 'a rectangle {x, y, w, h}')
    return dict(x=_number(value['x'], path + '/x'), y=_number(value['y'], path + '/y'),
                w=_number(value['w'], path + '/w', 1, COORDINATE), h=_number(value['h'], path + '/h', 1, COORDINATE))


def _group_from(value, path):
    """The plugin's workflow a group, or its words, came with; None: none."""
    if value is not None and (not isinstance(value, str) or not GROUP_NOTE_FROM.fullmatch(value)):
        raise _invalid(path, 'a workflow of a plugin: "<owner>/<plugin>/<its place in the list>"')
    return value


def _group_note(value, path):
    """What stands over a group's cards: {text, from}, None without words. `from`: the plugin's workflow they came with, for as long as nobody
    changed them, so that they are read in the language the page is in now; the words are kept for where that plugin is gone."""
    if value is None:
        return None
    if not isinstance(value, dict) or not set(value) <= {'text', 'from'} or not isinstance(value.get('text'), str) or len(value['text']) > GROUP_NOTE_MAX:
        raise _invalid(path, f'{{text, from}}: a text of up to {GROUP_NOTE_MAX} characters')
    came = _group_from(value.get('from'), path + '/from')
    return dict(text=value['text'], **({'from': came} if came else {})) if value['text'].strip() else None


def _field(name, value, path):
    if name == 'rect':
        return _rect(value, path)
    if name == 'fit':
        if (not isinstance(value, dict) or set(value) != {'h'} or type(value['h']) is not int
                or not FIT_LEAST <= value['h'] <= FIT_MOST):
            raise _invalid(path, f'{{h}}: a whole number from {FIT_LEAST} to {FIT_MOST}')
        return dict(h=value['h'])
    if name == 'natural':
        if (not isinstance(value, dict) or set(value) != {'width', 'height'}
                or not all(type(value[k]) is int and 0 < value[k] <= NATURAL_MAX for k in ('width', 'height'))):
            raise _invalid(path, f'{{width, height}}: whole numbers of pixels from 1 to {NATURAL_MAX}')
        return dict(width=value['width'], height=value['height'])
    if name == 'z':
        return _number(value, path)
    if name == 'title':
        if value is not None and not isinstance(value, str):
            raise _invalid(path, 'text, or null')
        return value
    if name == 'text':
        if value is not None and not isinstance(value, str):
            raise _invalid(path, 'text, or null')
        return value
    if name == 'locked':
        if not isinstance(value, bool):
            raise _invalid(path, 'true or false')
        return value
    if name == 'current':
        if value is not None:
            _identity(value, path)
        return value
    if name == 'ref':
        if value is not None and (not isinstance(value, str) or not 0 < len(value) <= MAX_REF):
            raise _invalid(path, f'an object reference such as job:<id> or work:<date>/<id> (up to {MAX_REF} characters), or null')
        return value
    if name == 'versions':
        if not isinstance(value, list):
            raise _invalid(path, 'a list of versions {id, ref, flag?}')
        versions, seen = [], set()
        for index, item in enumerate(value):
            if not isinstance(item, dict) or not set(item) <= set(VERSION_FIELDS):
                raise _invalid(f'{path}/{index}', 'a version {id, ref, flag?}')
            identity = _identity(item.get('id'), f'{path}/{index}/id')
            if identity in seen:
                raise _invalid(f'{path}/{index}/id', 'a version id used once on this card')
            seen.add(identity)
            version = dict(id=identity, ref=_field('ref', item.get('ref'), f'{path}/{index}/ref'))
            if 'flag' in item:
                if item['flag'] not in VERSION_FLAGS:
                    raise _invalid(f'{path}/{index}/flag', 'pick or reject (leave the field out for no mark)')
                version['flag'] = item['flag']
            versions.append(version)
        return versions
    if name in ('settings', 'legacy'):
        if value is not None and not isinstance(value, dict):
            raise _invalid(path, 'an object, or null')
        try:
            _dumps(value)
        except (ValueError, TypeError, RecursionError):
            raise _invalid(path, 'JSON values only: finite numbers, text, true, false, null, lists and objects') from None
        return deepcopy(value)
    raise _invalid(path, 'a card field: ' + ', '.join(UPDATABLE))


def _card(value, path):
    if not isinstance(value, dict):
        raise _invalid(path, 'a card object')
    unknown = set(value) - {'id', 'type', *CARD_FIELDS}
    if unknown:
        raise _invalid(path + '/' + sorted(unknown)[0], 'a card field: id, type, ' + ', '.join(CARD_FIELDS))
    kind = value.get('type')
    if kind not in CARD_TYPES and not (isinstance(kind, str) and PLUGIN_TYPE.fullmatch(kind)):
        raise _invalid(path + '/type', 'a card type: ' + ', '.join(CARD_TYPES) + ", or a plugin's <plugin>.<name>")
    if 'rect' not in value:
        raise _invalid(path + '/rect', 'a rectangle {x, y, w, h}')
    card = dict(id=_identity(value.get('id'), path + '/id'), type=value['type'])
    for name in CARD_FIELDS:
        if name in value:
            card[name] = _field(name, value[name], f'{path}/{name}')
    card.setdefault('locked', False)
    card.setdefault('current', None)
    card.setdefault('versions', [])
    return card


def _point(value, path):
    if not isinstance(value, dict) or set(value) != {'x', 'y'}:
        raise _invalid(path, 'a point {x, y}')
    return dict(x=_number(value['x'], path + '/x'), y=_number(value['y'], path + '/y'))


def _note_field(name, value, path):
    if name == 'rect':
        return _rect(value, path)
    if name in ('p1', 'p2'):
        return _point(value, path)
    if name == 'z':
        return _number(value, path)
    if name == 'text':
        if not isinstance(value, str):
            raise _invalid(path, 'text')
        return value
    if name == 'locked':
        if not isinstance(value, bool):
            raise _invalid(path, 'true or false')
        return value
    for field, allowed in (('color', NOTE_COLORS), ('size', NOTE_SIZES), ('shape', NOTE_SHAPES)):
        if name == field:
            if value not in allowed:
                raise _invalid(path, f'one of {", ".join(allowed)}')
            return value
    raise _invalid(path, 'an annotation field: ' + ', '.join(NOTE_UPDATABLE))


def _note_shape(note, path):
    """What each kind holds: a text or a shape a rect, an arrow its two points; a shape's form, only a shape."""
    kind = note['kind']
    want = {'arrow': ('p1', 'p2')}.get(kind, ('rect',))
    for name in ('rect', 'p1', 'p2'):
        if (name in want) != (name in note):
            raise _invalid(f'{path}/{name}', ('an annotation of kind %s has %s' % (kind, ' and '.join(want))) if name in want
                           else f'no {name} on an annotation of kind {kind}')
    if 'shape' in note and kind != 'shape':
        raise _invalid(path + '/shape', 'no shape form on an annotation of kind ' + kind)
    if kind == 'text':
        note['rect'] = dict(note['rect'], w=max(note['rect']['w'], NOTE_TEXT_MIN[0]), h=max(note['rect']['h'], NOTE_TEXT_MIN[1]))
    return note


# Arrows are drawn without text. A file written before this rule may hold an arrow with text: it is read, changed,
# undone, restored and imported as it is; only a new write (add_note, or update_note setting text) is refused.
ARROW_TEXT = 'no text on an annotation of kind arrow'


def _note(value, path):
    if not isinstance(value, dict):
        raise _invalid(path, 'an annotation object')
    unknown = set(value) - {'id', *NOTE_FIELDS}
    if unknown:
        raise _invalid(path + '/' + sorted(unknown)[0], 'an annotation field: id, ' + ', '.join(NOTE_FIELDS))
    if value.get('kind') not in NOTE_KINDS:
        raise _invalid(path + '/kind', 'an annotation kind: ' + ', '.join(NOTE_KINDS))
    note = dict(id=_identity(value.get('id'), path + '/id'), kind=value['kind'])
    for name in NOTE_UPDATABLE:
        if name in value:
            note[name] = _note_field(name, value[name], f'{path}/{name}')
    note.setdefault('z', 0)
    note.setdefault('color', 'yellow' if note['kind'] == 'text' else 'ink')
    note.setdefault('size', 'm')
    note.setdefault('locked', False)
    if note['kind'] == 'shape':
        note.setdefault('shape', 'rect')
    if note['kind'] != 'arrow':
        note.setdefault('text', '')
    return _note_shape(note, path)


def _end(value, path, document):
    if not isinstance(value, dict) or not set(value) <= {'card', 'port'} or 'card' not in value:
        raise _invalid(path, 'an end {card, port}')
    card = _identity(value['card'], path + '/card')
    if card not in document['cards']:
        raise _refused('unknown_card', path + '/card')
    port = value.get('port')
    if port is not None and (not isinstance(port, str) or len(port) > 64):
        raise _invalid(path + '/port', 'a port name of up to 64 characters')
    return dict(card=card, port=port)


def _link_fields(link, values, path):
    """Set the optional fields in `values` on `link` (None removes one), then check them against its use: a time only
    on a middle-frame link, mode and voice_only only on a sound link, a range only with mode original, depth or lines but not
    both; a start is kept only on a reference or a sound used as one. Whether the link fits its target (media kind, how many) is for plan, not the store."""
    for name, value in values.items():
        if name not in LINK_FIELDS:
            raise _invalid(f'{path}/{name}', 'a link field: ' + ', '.join(LINK_FIELDS))
        if value is None:
            if name in ('use', 'order'):
                raise _invalid(f'{path}/{name}', 'a value: a link always has a use and an order')
            link.pop(name, None)
        elif name == 'use':
            if value not in LINK_USES:
                raise _invalid(f'{path}/use', 'a link use: ' + ', '.join(LINK_USES))
            link['use'] = value
        elif name == 'order':
            link['order'] = _number(value, f'{path}/order')
        elif name == 'at':
            link['at'] = _number(value, f'{path}/at', 0, 3600)
        elif name == 'mode':
            if value not in ('reference', 'original'):
                raise _invalid(f'{path}/mode', 'reference or original')
            link['mode'] = value
        elif name == 'early_steps':
            # A reference video guides only this many first steps; absent, all of them.
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise _invalid(f'{path}/early_steps', 'a whole number of steps from 1')
            link['early_steps'] = value
        elif name == 'start':
            # Seconds into a longer reference where the part used begins; from the beginning is not stored.
            if _number(value, f'{path}/start', 0):
                link['start'] = value
            else:
                link.pop('start', None)
        elif name == 'mask':
            if not isinstance(value, str) or not MASK.match(value):
                raise _invalid(f'{path}/mask', 'the input file of a PNG mask, as an upload names it')
            link['mask'] = value
            if 'mask_of' not in values:
                link.pop('mask_of', None)           # another area, drawn on a picture nobody named
        elif name == 'mask_of':
            if not isinstance(value, str) or not 0 < len(value) <= MAX_REF:
                raise _invalid(f'{path}/mask_of', 'the reference of the picture the mask was drawn on')
            link['mask_of'] = value
        elif name == 'range':
            if (not isinstance(value, dict) or set(value) != {'start_sample', 'end_sample'}
                    or any(isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= MAX_SAMPLE for v in value.values())
                    or value['end_sample'] <= value['start_sample']):
                raise _invalid(f'{path}/range', 'a range {start_sample, end_sample} of whole samples, the end after the start')
            link['range'] = dict(start_sample=value['start_sample'], end_sample=value['end_sample'])
        else:
            if not isinstance(value, bool):
                raise _invalid(f'{path}/{name}', 'true or false')
            link[name] = value
    if 'at' in link and link['use'] != 'middle':
        raise _invalid(f'{path}/at', 'no time: only a middle frame link has one')
    for name in ('mode', 'voice_only'):
        if name in link and link['use'] != 'sound':
            raise _invalid(f'{path}/{name}', f'no {name}: only a sound link has one')
    if 'mask' in link and link['use'] != 'refine':
        raise _invalid(f'{path}/mask', 'no mask: only a refine link (the picture to change) has one')
    if 'mask' not in link:
        link.pop('mask_of', None)
    if 'range' in link and link.get('mode') != 'original':
        raise _invalid(f'{path}/range', 'no range: only a sound link used as is (mode original) has one')
    # A start left on a link whose use now reads the whole file (or a sound's own range) is dropped, not refused.
    if link['use'] not in ('reference', 'sound') or link.get('mode') == 'original':
        link.pop('start', None)
    # The same for the first steps a reference video guides.
    if link['use'] != 'reference':
        link.pop('early_steps', None)
    if link.get('depth') and link.get('lines'):
        raise _invalid(f'{path}/lines', 'depth or lines, not both')
    return link


def _onward(links):
    """{card: {link id: the card it leads to}} for the generating links."""
    onward = {}
    for identity, link in links.items():
        if link['use'] in GENERATING:
            onward.setdefault(link['from']['card'], {})[identity] = link['to']['card']
    return onward


def _no_cycle(onward, link, path):
    """Refuse `link` when following generating links from where it ends arrives where it starts (its own earlier
    form left out)."""
    if link['use'] not in GENERATING:
        return
    start, goal, skip = link['to']['card'], link['from']['card'], link['id']
    seen, todo = {start}, [start]
    while todo:
        card = todo.pop()
        if card == goal:
            raise _refused('cycle', path)
        for identity, following in onward.get(card, {}).items():
            if identity != skip and following not in seen:
                seen.add(following)
                todo.append(following)


def _acyclic(document):
    """Whether no card depends on itself through generating links (checked after undo, redo and restoring)."""
    onward = {}
    for link in document['links'].values():
        if link['use'] in GENERATING:
            onward.setdefault(link['from']['card'], []).append(link['to']['card'])
    state = {}
    for root in onward:
        if root in state:
            continue
        stack = [(root, iter(onward.get(root, ())))]
        state[root] = 1
        while stack:
            card, following = stack[-1]
            for nxt in following:
                if state.get(nxt) == 1:
                    return False
                if nxt not in state:
                    state[nxt] = 1
                    stack.append((nxt, iter(onward.get(nxt, ()))))
                    break
            else:
                state[card] = 2
                stack.pop()
    return True


def _link(value, path, change):
    document = change.document
    if not isinstance(value, dict) or not set(value) <= {'id', 'from', 'to', *LINK_FIELDS}:
        raise _invalid(path, 'a link {id, from, to, ' + ', '.join(LINK_FIELDS) + '}')
    link = dict(id=_identity(value.get('id'), path + '/id'), **{'from': _end(value.get('from'), path + '/from', document)},
                to=_end(value.get('to'), path + '/to', document))
    if link['from']['card'] == link['to']['card']:
        raise _refused('self_link', path + '/to')
    if value.get('use') not in LINK_USES:
        raise _invalid(path + '/use', 'a link use: ' + ', '.join(LINK_USES))
    link['use'], link['order'] = value['use'], 0
    _link_fields(link, {name: value[name] for name in LINK_FIELDS if name in value and name != 'use'}, path)
    _no_cycle(change.onward(), link, path)
    return link


# Applying operations ------------------------------------------------------------------------------------------
PLACED = ('rect', 'z', 'fit')       # where a card stands on the canvas, not what it holds


def named_jobs(document):
    """The jobs the cards of `document` name: their versions', those of settings.running, a rewrite's."""
    found = {version['ref'][4:] for card in document['cards'].values() for version in card.get('versions') or ()
             if str(version.get('ref')).startswith('job:')}
    found.update(job for card in document['cards'].values() for job in running_jobs(card))
    for card in document['cards'].values():     # and the job writing a prompt enhance card's words
        state = (card.get('settings') or {}).get('enhance') if card['type'] == 'enhance' else None
        if isinstance(state, dict) and isinstance(state.get('job'), str):
            found.add(state['job'])
    return found


def _no_rewrite(card, now=None):
    """`card` as another canvas or an earlier state gives it, without the rewrite its prompt enhance card was waiting for:
    its words go to the card as it is on its own canvas (`now`), and it would wait for them for ever."""
    state = (card.get('settings') or {}).get('enhance') if card and card.get('type') == 'enhance' else None
    if not isinstance(state, dict) or 'job' not in state or state['job'] == (((now or {}).get('settings') or {}).get('enhance') or {}).get('job'):
        return card
    return dict(card, settings=dict(card['settings'], enhance={k: v for k, v in state.items() if k != 'job'}))


def _turn_back(document, start, end, others):
    """The patches that take a sentence's changes back (CanvasStore._turn_net) from `document`, and the cards that stay as
    they are because someone else changed them since: (patches, [card id]).

    A card someone changed stays whole, with the links the sentence gave it to cards that stay too. Groups are put back
    one by one, so a group the person made or changed since is still theirs and only loses the cards that go. Where a
    card stands is not its content: a card that was only moved or raised since goes back like the others, and one that
    stays keeps the place it was given."""
    start, end = dict(start), dict(end)
    for entry in others:
        now, old = (_value(document, *entry), end[entry]) if entry[0] == 'cards' else (None, None)
        if not now or not old or any(now.get(name) != old.get(name) for name in set(now) | set(old) if name not in PLACED):
            continue
        if start[entry] is not None:
            start[entry] = dict(start[entry], **{name: now[name] for name in PLACED if name in now and now[name] != old.get(name)})
        end[entry] = now
    held = {entry for entry in others if _value(document, *entry) != end[entry]}
    cards = document['cards']
    segments = ('segments', None)
    if segments in start:
        held.discard(segments)
        left = {segment['id']: set(segment['cards']) for segment in end[segments] or []}
        for segment in document['segments']:
            # A card the person put in a group is one they have used since.
            held |= {('cards', card) for card in segment['cards'] if card not in left.get(segment['id'], ()) and ('cards', card) in start}
    else:
        held |= {('cards', card) for segment in document['segments'] for card in segment['cards']
                 if ('cards', card) in start and start['cards', card] is None}
    going = {identity for (area, identity), old in start.items() if area == 'cards' and old is None and (area, identity) not in held}
    for (area, identity), old in start.items():
        link = end[area, identity]
        if area == 'links' and old is None and link is not None:
            ends = {link['from']['card'], link['to']['card']}
            if ends <= set(cards) and not ends & going and any(('cards', card) in held for card in ends):
                held.add((area, identity))
    grouped = document['segments']
    if segments in start:
        before = {segment['id']: segment for segment in start[segments] or []}
        after = {segment['id']: segment for segment in end[segments] or []}
        grouped = []
        for segment in document['segments']:
            if segment != after.get(segment['id']):
                grouped.append(segment)                          # changed since, or never the sentence's: theirs
            elif segment['id'] in before:
                grouped.append(before[segment['id']])
        there = {segment['id'] for segment in document['segments']}
        grouped += [segment for identity, segment in before.items() if identity not in after and identity not in there]
    without = lambda gone: [dict(segment, cards=[card for card in segment['cards'] if not gone(card)]) for segment in grouped]
    entries = [entry for entry in start if entry != segments]
    as_patches = lambda values: [dict(area=area, id=identity, value=values[area, identity]) for area, identity in entries]
    patches, skipped = _step_back(dict(document, segments=without(going.__contains__)), as_patches(start), as_patches(end), held)
    there = set(cards)
    for patch in patches:
        if patch['area'] == 'cards':
            (there.discard if patch['value'] is None else there.add)(patch['id'])
    final = without(lambda card: card not in there)
    if final != document['segments']:
        patches.append(dict(area='segments', id=None, value=final))
    return patches, sorted({item['id'] for item in skipped if item['area'] == 'cards' and item['id'] in cards})


class _Change:
    """Applies operations to a copy of the document and keeps each replaced top-level value for undo."""

    def __init__(self, document, now):
        self.document, self.now, self.before = document, now, {}
        # Indexes of the links, built when first asked and then kept up, so a change of many operations does not
        # read every link once for each of them.
        self._links = None                               # _onward(document['links'])
        self._ends = None                                # {card: {link id: None}}, the links that start or end there
        self.cut = {}                                    # {card: {link id: link}}, those into it that went with a removed card

    def onward(self):
        if self._links is None:
            self._links = _onward(self.document['links'])
        return self._links

    def touching(self, card):
        """The ids of the links that start or end at `card`."""
        if self._ends is None:
            self._ends = {}
            for identity, link in self.document['links'].items():
                self._index(identity, None, link)
        return self._ends.get(card, ())

    def _index(self, identity, old, new):
        """Link `identity` goes from `old` to `new` (either may be None) in whichever indexes have been built."""
        if old is not None:
            if self._links is not None:
                self._links.get(old['from']['card'], {}).pop(identity, None)
            if self._ends is not None:
                for end in ('from', 'to'):
                    self._ends.get(old[end]['card'], {}).pop(identity, None)
        if new is not None:
            if self._links is not None and new['use'] in GENERATING:
                self._links.setdefault(new['from']['card'], {})[identity] = new['to']['card']
            if self._ends is not None:
                for end in ('from', 'to'):
                    self._ends.setdefault(new[end]['card'], {})[identity] = None

    def _keep(self, area, identity):
        key = (area, identity)
        if key not in self.before:
            self.before[key] = deepcopy(_value(self.document, area, identity))

    def touched(self):
        return [identity for area, identity in self.before if area == 'cards' and identity in self.document['cards']]

    def put(self, area, identity, value):
        self._keep(area, identity)
        if area == 'links':
            self._index(identity, self.document.get('links', {}).get(identity), value)
        if value is None:
            self.document.get(area, {}).pop(identity, None)
        else:
            self.document.setdefault(area, {})[identity] = value

    def whole(self, area, value):
        if area == 'links':
            self._links = self._ends = None
        self._keep(area, None)
        self.document[area] = value

    def segments(self, value):
        self.whole('segments', value)

    def patch(self, patch):
        if patch['area'] in WHOLE:
            self.whole(patch['area'], deepcopy(patch['value']))
        else:
            self.put(patch['area'], patch['id'], deepcopy(patch['value']))

    def inverse(self):
        return [dict(area=area, id=identity, value=value) for (area, identity), value in self.before.items()]

    def after(self):
        return [dict(area=area, id=identity, value=deepcopy(_value(self.document, area, identity))) for area, identity in self.before]


def _value(document, area, identity):
    return document[area] if area in WHOLE else document.get(area, {}).get(identity)


def _apply(change, operation, path, *, imported=False):
    """`imported`: the operation carries a file that already exists (_imported), not a new write."""
    document = change.document
    if not isinstance(operation, dict):
        raise _invalid(path, 'an operation object')
    kind = operation.get('op')
    if kind == 'add':
        card = _card(operation.get('card'), path + '/card')
        if card['id'] in document['cards'] or card['id'] in document['trash']:
            raise _invalid(path + '/card/id', 'an id no other card on this canvas uses')
        # A new card has made nothing (a copy of one that has, too); an imported one keeps what it had (_imported).
        if is_node(card) and 'settings' in card and not imported:
            card['settings'] = _with_results(card, card['settings'], {})
        if 'settings' in card:
            card['settings'] = _sound(card['settings'])
        change.put('cards', card['id'], _by_plugin(operation, None, card, path))
    elif kind == 'update':
        identity = _identity(operation.get('id'), path + '/id')
        if identity not in document['cards']:
            raise _gone(path + '/id', 'a card on this canvas')
        values = operation.get('set')
        if not isinstance(values, dict) or not values:
            raise _invalid(path + '/set', 'the fields to change: ' + ', '.join(UPDATABLE))
        card = deepcopy(document['cards'][identity])
        for name, value in values.items():
            if name not in UPDATABLE:
                raise _invalid(f'{path}/set/{name}', 'a card field: ' + ', '.join(UPDATABLE))
            card[name] = _field(name, value, f'{path}/set/{name}')
        if 'settings' in values:
            card['settings'] = _with_mark(_with_results(card, card['settings'], results(document['cards'][identity])), document['cards'][identity])
        card = _named_since(change, document['cards'][identity], card)
        change.put('cards', identity, _by_plugin(operation, document['cards'][identity], card, path))
    elif kind == 'results':
        identity = _identity(operation.get('id'), path + '/id')
        if identity not in document['cards']:
            raise _gone(path + '/id', 'a card on this canvas')
        card = deepcopy(document['cards'][identity])
        if not is_node(card):
            raise _invalid(path + '/id', "a plugin node's card")
        unknown = set(operation) - {'op', 'id', 'version', *RESULTS}
        if unknown:
            raise _invalid(f'{path}/{sorted(unknown)[0]}', 'id, outputs, made, version')
        card['settings'] = _with_results(card, card.get('settings') or {}, _results(operation, path))
        if operation.get('version') is not None:
            # Its main result, when that is one picture, video or sound: a version of the card itself, the one it shows.
            version = _field('versions', [operation['version']], path + '/version')[0]
            if version.get('ref') is None:
                raise _invalid(path + '/version', '{id, ref}')
            card['versions'] = _field('versions', [*card['versions'], version], path + '/version')
            card['current'] = version['id']
        change.put('cards', identity, card)
        _mark_words(change, card)
    elif kind == 'fit':
        # The height a plugin's card is drawn at (its type "<plugin>.<name>"; a plugin node's card has its own size).
        identity = _identity(operation.get('id'), path + '/id')
        if identity not in document['cards']:
            raise _gone(path + '/id', 'a card on this canvas')
        card = deepcopy(document['cards'][identity])
        if not is_plugin_card(card):
            raise _invalid(path + '/id', "a plugin's card")
        card['fit'] = _field('fit', dict(h=operation.get('h')), path + '/h')
        change.put('cards', identity, card)
    elif kind == 'remove':
        identity = _identity(operation.get('id'), path + '/id')
        if identity not in document['cards']:
            raise _gone(path + '/id', 'a card on this canvas')
        links = {key: document['links'][key] for key in change.touching(identity)}
        words = _words_naming(change, identity, links.values())
        for key, link in links.items():
            change.put('links', key, None)
            change.cut.setdefault(link['to']['card'], {})[key] = link
        segments = [dict(segment, cards=[c for c in segment['cards'] if c != identity]) for segment in document['segments']]
        if segments != document['segments']:
            change.segments(segments)
        change.put('trash', identity, dict(card=document['cards'][identity], links=list(links.values()), at=change.now, **words))
        change.put('cards', identity, None)
    elif kind == 'add_note':
        note = _note(operation.get('note'), path + '/note')
        # A new arrow holds no text (the page never writes one); an imported file's arrow keeps what it holds.
        if note['kind'] == 'arrow' and 'text' in note and not imported:
            raise _invalid(path + '/note/text', ARROW_TEXT)
        notes = document.get('notes', {})
        if note['id'] in notes:
            raise _invalid(path + '/note/id', 'an id no other annotation on this canvas uses')
        change.put('notes', note['id'], note)
    elif kind == 'update_note':
        identity = _identity(operation.get('id'), path + '/id')
        if identity not in document.get('notes', {}):
            raise _gone(path + '/id', 'an annotation on this canvas')
        values = operation.get('set')
        if not isinstance(values, dict) or not values:
            raise _invalid(path + '/set', 'the fields to change: ' + ', '.join(NOTE_UPDATABLE))
        note = deepcopy(document['notes'][identity])
        for name, value in values.items():
            if name not in NOTE_UPDATABLE:
                raise _invalid(f'{path}/set/{name}', 'an annotation field: ' + ', '.join(NOTE_UPDATABLE))
            # Only what this update sets: an arrow that already holds text keeps it and takes its other changes.
            if name == 'text' and note['kind'] == 'arrow':
                raise _invalid(f'{path}/set/text', ARROW_TEXT)
            note[name] = _note_field(name, value, f'{path}/set/{name}')
        change.put('notes', identity, _note_shape(note, path))
    elif kind == 'remove_note':
        identity = _identity(operation.get('id'), path + '/id')
        if identity not in document.get('notes', {}):
            raise _gone(path + '/id', 'an annotation on this canvas')
        change.put('notes', identity, None)
    elif kind == 'restore':
        identity = _identity(operation.get('id'), path + '/id')
        kept = document['trash'].get(identity)
        if kept is None:
            raise _gone(path + '/id', 'a card in this canvas\'s recently removed cards')
        change.put('cards', identity, kept['card'])
        change.put('trash', identity, None)
        for link in kept['links']:
            ends = (link['from']['card'], link['to']['card'])
            if all(end in document['cards'] for end in ends) and link['id'] not in document['links']:
                # Links added while the card was away may make one of its own links close a loop.
                _no_cycle(change.onward(), link, path + '/id')
                change.put('links', link['id'], link)
    elif kind == 'link':
        link = _link(operation.get('link'), path + '/link', change)
        if link['id'] in document['links']:
            raise _invalid(path + '/link/id', 'an id no other link on this canvas uses')
        change.put('links', link['id'], link)
    elif kind == 'update_link':
        identity = _identity(operation.get('id'), path + '/id')
        if identity not in document['links']:
            raise _gone(path + '/id', 'a link on this canvas')
        values = operation.get('set')
        if not isinstance(values, dict) or not values:
            raise _invalid(path + '/set', 'the link fields to change: ' + ', '.join(LINK_FIELDS))
        link = _link_fields(deepcopy(document['links'][identity]), values, path + '/set')
        _no_cycle(change.onward(), link, path)
        change.put('links', identity, link)
    elif kind == 'unlink':
        identity = _identity(operation.get('id'), path + '/id')
        if identity not in document['links']:
            raise _gone(path + '/id', 'a link on this canvas')
        change.put('links', identity, None)
    elif kind == 'group':
        segment = operation.get('segment')
        if not isinstance(segment, dict) or not set(segment) <= {'id', 'title', 'cards', 'production', 'note', 'from'}:
            raise _invalid(path + '/segment', 'a segment {id, title, cards, note, from}')
        identity = _identity(segment.get('id'), path + '/segment/id')
        if any(s['id'] == identity for s in document['segments']):
            raise _invalid(path + '/segment/id', 'an id no other segment on this canvas uses')
        cards = segment.get('cards', [])
        if (not isinstance(cards, list) or len(set(map(str, cards))) != len(cards)
                or any(not isinstance(c, str) or c not in document['cards'] for c in cards)):
            raise _invalid(path + '/segment/cards', 'cards on this canvas, each once')
        title = _field('title', segment.get('title'), path + '/segment/title')
        production = segment.get('production')
        if production is not None:
            _identity(production, path + '/segment/production')
        others = [dict(s, cards=[c for c in s['cards'] if c not in cards]) for s in document['segments']]
        note = _group_note(segment.get('note'), path + '/segment/note')
        came = _group_from(segment.get('from'), path + '/segment/from')
        change.segments(others + [dict(id=identity, title=title, cards=list(cards), production=production, **(dict(note=note) if note else {}), **({'from': came} if came else {}))])
    elif kind == 'join':
        # Cards into a segment already there (a card made inside a group on the page): they leave any other segment
        # and follow its own cards; one already in it stays where it is.
        identity = _identity(operation.get('segment'), path + '/segment')
        if not any(s['id'] == identity for s in document['segments']):
            raise _gone(path + '/segment', 'a segment on this canvas')
        cards = operation.get('cards')
        if (not isinstance(cards, list) or not cards or len(set(map(str, cards))) != len(cards)
                or any(not isinstance(c, str) or c not in document['cards'] for c in cards)):
            raise _invalid(path + '/cards', 'cards on this canvas, each once')
        change.segments([dict(s, cards=s['cards'] + [c for c in cards if c not in s['cards']]) if s['id'] == identity
                         else dict(s, cards=[c for c in s['cards'] if c not in cards]) for s in document['segments']])
    elif kind == 'leave':
        # Cards out of whatever segment holds them (a card dragged out of its group). One in none, or not on the canvas,
        # is passed over, so sending it again changes nothing; a segment left with no card stays, as with join.
        cards = operation.get('cards')
        if not isinstance(cards, list) or not cards or any(not isinstance(c, str) for c in cards):
            raise _invalid(path + '/cards', 'the ids of the cards to take out of their segments')
        left = [dict(s, cards=[c for c in s['cards'] if c not in cards]) for s in document['segments']]
        if left != document['segments']:
            change.segments(left)
    elif kind == 'ungroup':
        identity = _identity(operation.get('segment'), path + '/segment')
        if not any(s['id'] == identity for s in document['segments']):
            raise _gone(path + '/segment', 'a segment on this canvas')
        change.segments([s for s in document['segments'] if s['id'] != identity])
    elif kind == 'reorder':
        identity = _identity(operation.get('segment'), path + '/segment')
        found = [s for s in document['segments'] if s['id'] == identity]
        if not found:
            raise _gone(path + '/segment', 'a segment on this canvas')
        cards = operation.get('cards')
        if not isinstance(cards, list) or sorted(map(str, cards)) != sorted(found[0]['cards']):
            raise _invalid(path + '/cards', 'the same cards the segment holds, in the new order')
        change.segments([dict(s, cards=list(cards)) if s['id'] == identity else s for s in document['segments']])
    elif kind == 'title':
        segment = _identity(operation.get('segment'), path + '/segment')
        if not any(s['id'] == segment for s in document['segments']):
            raise _gone(path + '/segment', 'a segment on this canvas')
        title = _field('title', operation.get('title'), path + '/title')
        change.segments([dict(s, title=title) if s['id'] == segment else s for s in document['segments']])
    elif kind == 'describe':
        # What a group is for and how it is used, over its cards; null, or words with nothing in them: it says nothing any more.
        segment = _identity(operation.get('segment'), path + '/segment')
        if not any(s['id'] == segment for s in document['segments']):
            raise _gone(path + '/segment', 'a segment on this canvas')
        note = _group_note(operation.get('note'), path + '/note')
        change.segments([dict({name: value for name, value in s.items() if name != 'note'}, **(dict(note=note) if note else {})) if s['id'] == segment else s
                         for s in document['segments']])
    elif kind == 'settings':
        values = operation.get('set')
        if not isinstance(values, dict) or not values:
            raise _invalid(path + '/set', 'the canvas settings to change: ' + ', '.join(SETTINGS))
        settings = dict(document['settings'])
        for name, value in values.items():
            if name not in SETTINGS:
                raise _invalid(f'{path}/set/{name}', 'a canvas setting: ' + ', '.join(SETTINGS))
            if value is None:
                settings.pop(name, None)
                continue
            if not isinstance(value, dict):
                raise _invalid(f'{path}/set/{name}', 'an object, or null to clear it')
            try:
                size = len(_dumps(value).encode())
            except (ValueError, TypeError, RecursionError):
                raise _invalid(f'{path}/set/{name}', 'JSON values only: finite numbers, text, true, false, null, lists and objects') from None
            if size > SETTINGS[name]:
                raise CanvasError('too_large', f'This setting holds at most {SETTINGS[name]} bytes.', path=f'{path}/set/{name}')
            settings[name] = deepcopy(value)
        change.whole('settings', settings)
    elif kind in ('remove_version', 'restore_version', 'split'):
        identity = _identity(operation.get('card'), path + '/card')
        if identity not in document['cards']:
            raise _gone(path + '/card', 'a card on this canvas')
        source = document['cards'][identity]
        version = _identity(operation.get('version'), path + '/version')
        ids = [item['id'] for item in source['versions']]
        slot = f'{identity}/{version}'
        if kind == 'restore_version':
            kept = document['trash_versions'].get(slot)
            if kept is None or version in ids:
                raise _gone(path + '/version', 'a version of this card among the recently removed ones')
            versions = list(source['versions'])
            versions.insert(min(kept['index'], len(versions)), kept['version'])
            change.put('cards', identity, dict(source, versions=versions))
            change.put('trash_versions', slot, None)
            return
        if version not in ids:
            raise _gone(path + '/version', 'a version of this card')
        index = ids.index(version)
        if kind == 'remove_version':
            change.put('trash_versions', slot, dict(card=identity, version=source['versions'][index], index=index, at=change.now))
            change.put('cards', identity, dict(source, versions=[item for item in source['versions'] if item['id'] != version]))
            return
        new = _identity(operation.get('id'), path + '/id')
        if new in document['cards'] or new in document['trash']:
            raise _invalid(path + '/id', 'an id no other card on this canvas uses')
        branch = dict(id=new, type=source['type'], rect=_rect(operation.get('rect'), path + '/rect'), z=source.get('z', 0),
                      title=source.get('title'), locked=False, current=version, versions=[deepcopy(source['versions'][index])],
                      settings=_with_results(source, deepcopy(source.get('settings')), {}))
        change.put('cards', new, {name: value for name, value in branch.items() if value is not None or name == 'current'})
    else:
        raise _invalid(path + '/op', 'an operation: add, update, remove, restore, link, unlink, group, join, leave, ungroup, reorder, title, '
                                     'remove_version, restore_version, split, settings, update_link, add_note, update_note, remove_note')


def _operations(value, *, engine=False):
    """A change's operations: any number of them, applied together or not at all, and taken back by one undo. Fit
    operations come alone: a change of layout (layout()). A results operation is taken from the engine alone."""
    if not isinstance(value, list) or not value:
        raise _invalid('/operations', 'a list of one or more operations')
    for index, operation in enumerate(() if engine else value):
        if isinstance(operation, dict) and operation.get('op') == 'results':
            raise _invalid(f'/operations/{index}/op', "an operation other than results: only the engine writes what a plugin's node made")
    fits = sum(1 for operation in value if isinstance(operation, dict) and operation.get('op') == 'fit')
    if fits and fits != len(value):
        raise _invalid('/operations', 'fit operations alone, or none')


def layout(operations):
    """Whether a change only says how tall plugins' cards are drawn: it is kept as a change of layout, not one of its
    author's (undo and redo pass it by, and it does not end what their redo could bring back)."""
    return isinstance(operations, list) and bool(operations) and all(
        isinstance(operation, dict) and operation.get('op') == 'fit' for operation in operations)


def is_plugin_card(card):
    """A plugin's own card ("<plugin>.<name>"), not a plugin node's ("<plugin>.node-<name>")."""
    kind = card.get('type') if isinstance(card, dict) else None
    return isinstance(kind, str) and '.' in kind and '.node-' not in kind


def without_fit(value):
    """A card as compared for undo and proposals: its fit is layout, which the page writes again whenever it differs."""
    return {name: item for name, item in value.items() if name != 'fit'} if isinstance(value, dict) else value


def dry_run(document, operations, now, by=None):
    """What `operations` would do to `document` without storing anything: (new document, inverse, after), each a copy.
    Raises CanvasError exactly as apply() would for the same operations on that document."""
    _operations(operations)
    change = _Change(deepcopy(document), now)
    for index, operation in enumerate(operations):
        _apply(change, operation, f'/operations/{index}')
    _consistent(change)
    _start_uploads(change)
    _follow_first(change)
    canvas_prompts.keep(change, by)
    return change.document, change.inverse(), change.after()


def _consistent(change):
    """After all of a change's operations: each card it touched shows one of its own versions, or none."""
    for identity in change.touched():
        card = change.document['cards'][identity]
        if card['current'] is not None and card['current'] not in [item['id'] for item in card['versions']]:
            raise _invalid(f'/cards/{identity}/current', 'the id of one of this card\'s versions, or null')


def _start_uploads(change):
    """The links a change leaves, and those from a card it changed (it may now show an upload), are stored as as_used
    reads them, so an open page is sent what a reload would show."""
    touched = {}
    for area, identity in list(change.before):
        if area == 'links':
            touched[identity] = None
        elif area == 'cards':
            touched.update(dict.fromkeys(change.touching(identity)))
    for identity in touched:
        link = change.document['links'].get(identity)
        if link is not None and _from_upload(change.document, link):
            change.put('links', identity, _started(change.document, link))


SIZE_TIERS = (0.5, 0.75, 0.98, 1.5, 2)                    # the panel's sizes, in 1024 x 1024 pixels
FRAME, SIZE = re.compile(r'[1-9]\d?:[1-9]\d?'), re.compile(r'([1-9]\d{1,4})x([1-9]\d{1,4})')
DEFAULT_FRAME = '16:9'
FOLLOWS = 'input'                                         # settings.aspect of a shot that takes the shape of its first or last frame
SHOWN = ('first', 'last')                                 # the links whose picture is in the video as it is: the first one there gives the shape


def _size(settings):
    """(width, height) when the settings have a whole size, else None."""
    size = settings.get('width'), settings.get('height')
    return size if all(isinstance(side, (int, float)) and not isinstance(side, bool) and side > 0 for side in size) else None


def _usual(settings):
    """How large a video is when nobody chose a size, in 1024 x 1024 pixels: by the shot's own video model."""
    from .video_models import find
    model = find(settings.get('video_model')) if isinstance(settings.get('video_model'), str) else None
    return ((model or {}).get('size') or {}).get('usual', 0.98)


def _pixels(settings):
    """The pixels the settings ask for, in 1024 x 1024: one of the panel's sizes when it is near one."""
    size = _size(settings)
    asked = settings.get('megapixels')
    asked = asked if isinstance(asked, (int, float)) and not isinstance(asked, bool) and 0 < asked <= 16 else _usual(settings)
    pixels = size[0] * size[1] / 1024 ** 2 if size else asked
    tier = min((_usual(settings), *SIZE_TIERS), key=lambda known: abs(known - pixels))
    return tier if abs(tier - pixels) < 0.06 * tier else pixels


def _sized(settings, over):
    """{width, height} of that shape at the size the settings have (web/studio_size.js canvasDimensions)."""
    total = _pixels(settings) * 1024 ** 2
    side = lambda value: min(LONGEST_SIDE, max(256, round(math.sqrt(value) / 32) * 32))
    return dict(width=side(total * over), height=side(total / over))


def _named_shape(size):
    """The width over the height of the frame a size is: the named one it reads as (a side is rounded to 32, so another number of
    pixels worked out in the rounded shape could end in no named one), else its own."""
    from .recipe import aspect_of
    width, height = aspect_of(*(round(side) for side in size)).split(':')
    return int(width) / int(height)


def in_frame(settings, aspect):
    """The settings a shot has with that frame named and no size: the pixels it asks for stay (page: core/aspect.ts sizeIn)."""
    width, height = (int(side) for side in aspect.split(':'))
    kept, sized = {key: value for key, value in settings.items() if key not in ('width', 'height', 'megapixels')}, _sized(settings, width / height)
    usual = sized == _sized(dict(video_model=settings.get('video_model')), width / height)          # the usual size: the frame's name alone says it
    return dict(kept, aspect=aspect, **({} if usual else sized))


def _shape(change, card, measure):
    """The width over the height of what a card shows. An uploaded file the page could not read is measured here and the
    card keeps its size, so it is drawn in it too."""
    from .canvas_box import ratio
    shown = next((item for item in card.get('versions') or () if item['id'] == card.get('current')), card)
    ref = str(shown.get('ref') or '')
    if measure is not None and not card.get('natural') and ref.startswith('input:'):
        size = measure(ref)
        if size and max(size) <= NATURAL_MAX:
            card = dict(card, natural=dict(width=size[0], height=size[1]))
            change.put('cards', card['id'], card)
    return ratio(card)


def _shown(links, identity):
    """The link whose picture gives a shot its shape: its first frame, else its last frame, or None."""
    into = [link for link in links if link['to']['card'] == identity and link.get('enabled') is not False]
    return next((link for use in SHOWN for link in into if link['use'] == use), None)


def _followed(change, card, links, measure):
    """The shot's settings as its first frame (or, without one, its last: _shown) decides them, or None when they stay. Its
    frame is taken from that picture, or that video's frame, until the person chooses one or a video is made in it;
    `aspect_free` marks a frame or size that came with the card and was not chosen, `aspect_before` the one to go back to
    (a frame's name, or 'width x height'), `aspect_drawn` the size each video made for an earlier first frame is still drawn at, by version."""
    settings, document = card.get('settings') or {}, change.document
    aspect, size = settings.get('aspect'), _size(settings)
    following, made = aspect == FOLLOWS, bool(card.get('versions'))
    free = not made and (settings.get('aspect_free') is True or not aspect and not size)
    if card['type'] != 'shot' or card.get('locked') or not (following or free):
        return None
    into = [link for link in links if link['to']['card'] == card['id'] and link.get('enabled') is not False]
    link = _shown(links, card['id'])
    source = document['cards'].get(link['from']['card']) if link else None
    # The pixels asked for are in the width and height from here on: a request takes those over `megapixels`.
    kept = {key: value for key, value in settings.items() if key not in ('aspect', 'width', 'height', 'megapixels', 'aspect_before')}
    if source is not None:
        over = _shape(change, source, measure)
        if over is None:
            return None if size or not following else dict(kept, aspect=DEFAULT_FRAME)   # an unreadable file
        before = settings.get('aspect_before') if following else aspect or (f'{size[0]}x{size[1]}' if size else None)
        sized = _sized(settings, over)
        was = change.before.get(('cards', card['id'])) or change.document['cards'][card['id']]
        if made and size and (was.get('settings') or {}).get('aspect') == FOLLOWS and sized != dict(width=size[0], height=size[1]) \
                and _size(was.get('settings') or {}) == size:
            # Another first or last frame is for the next video: the one already made stays on the card as it is.
            drawn, versions = settings.get('aspect_drawn'), [item['id'] for item in card['versions']]
            drawn = {key: value for key, value in drawn.items() if key in versions} if isinstance(drawn, dict) else {}
            kept['aspect_drawn'] = dict({key: dict(width=size[0], height=size[1]) for key in versions}, **drawn)
        return dict(kept, aspect=FOLLOWS, **sized, **(dict(aspect_before=before) if before else {}))
    # No first or last frame. A shot that has its size keeps it unless the link was just taken away: one with a video made in it,
    # one that extends a video and a copy stay as they are.
    unlinked = any(area == 'links' and was is not None and was['use'] in SHOWN and was['to']['card'] == card['id']
                   for (area, _), was in change.before.items())
    earlier = change.before.get(('cards', card['id']))
    # A page that has not heard yet that the frame is gone sends "follows" again with its other settings.
    unlinked = unlinked or earlier is not None and (earlier.get('settings') or {}).get('aspect') != FOLLOWS
    if not following or size and (made or not unlinked or any(link['use'] == 'continue' for link in into)):
        return None
    before = str(settings.get('aspect_before') or '')
    exact = SIZE.fullmatch(before)
    if exact:
        old = dict(width=int(exact[1]), height=int(exact[2]))
        same = abs(_pixels(old) - _pixels(settings)) < 0.03 * _pixels(old)
        return dict(kept, **(old if same else _sized(settings, _named_shape((old['width'], old['height'])))))
    named = before if FRAME.fullmatch(before) else None
    a, b = (int(side) for side in (named or DEFAULT_FRAME).split(':'))
    if _sized(settings, a / b) == _sized(dict(video_model=settings.get('video_model')), a / b):     # the usual size: the frame's name alone says it
        return dict(kept, **(dict(aspect=named) if named else {}))
    return dict(kept, **_sized(settings, a / b), **({} if named else dict(aspect_free=True)))


def _chosen(change, card, links, measure):
    """The shot's settings with the marks of _followed as this change leaves them: a frame or a size given by hand is the
    person's (or the assistant's) own, and "Match first frame" remembers the frame it replaces."""
    from .canvas_box import over
    settings = card.get('settings') or {}
    before = change.before.get(('cards', card['id']))
    if card['type'] != 'shot' or before is None:
        return settings
    was = before.get('settings') or {}
    old, aspect = was.get('aspect'), settings.get('aspect')
    plain = {key: value for key, value in settings.items() if key not in ('aspect_free', 'aspect_before', 'aspect_drawn')}
    size, before_size = _size(settings), _size(was)
    if old == FOLLOWS and settings.get('aspect_free') is True and was.get('aspect_before') and \
            (aspect or (f'{size[0]}x{size[1]}' if size else None)) == was['aspect_before']:
        return settings          # sent before the page heard that the shot follows: the frame nobody chose, not a choice
    if old == aspect == FOLLOWS:
        # Sent before the page heard what "follows" came to: what the service added stays.
        settings = dict({key: was[key] for key in ('aspect_before', 'aspect_drawn') if key in was}, **settings)
        if not size and before_size and not settings.get('megapixels'):
            settings.update(width=before_size[0], height=before_size[1])
    if settings.get('megapixels') and settings.get('megapixels') != was.get('megapixels') and size and size == before_size \
            and (aspect == FOLLOWS or settings.get('aspect_free') is True):
        shape = size[0] / size[1] if aspect == FOLLOWS else _named_shape(size)      # another number of pixels in the shape it has
        settings = {key: value for key, value in settings.items() if key not in ('width', 'height')}
        return dict(settings, **_sized(settings, shape))
    if aspect and aspect != old:
        if aspect != FOLLOWS:
            if (old == FOLLOWS or was.get('aspect_free') is True) and _size(settings) == _size(was):
                # The size beside it was the earlier frame's: left there, the request would take it over the one named.
                plain = {key: value for key, value in plain.items() if key not in ('width', 'height')}
            return plain
        size = _size(was)
        earlier = old or (f'{size[0]}x{size[1]}' if size else None)
        return dict(settings, aspect_before=earlier) if earlier and not settings.get('aspect_before') else settings
    if _size(settings) and _size(settings) != _size(was):
        if aspect != FOLLOWS:
            return plain
        link = _shown(links, card['id'])
        source = change.document['cards'].get(link['from']['card']) if link else None
        shape = _shape(change, source, measure) if source else None
        # Another of the panel's sizes in the same shape still follows; a size of its own does not.
        if shape and abs(over(settings) / shape - 1) > 0.05:
            plain.pop('aspect')
            return plain
    return settings


def _follow_first(change, measure=None):
    """The shots a change concerns take the shape of their first or last frame (_followed): those whose links or own settings
    changed, and those started from a card that changed, one after another down a row of shots. `measure(ref)` gives
    the size of an uploaded file the page could not read (a phone's HEVC video), as it is shown."""
    waiting, ran = {}, 0
    for area, identity in list(change.before):
        if area == 'cards':
            waiting[identity] = None
        elif area == 'links':
            for link in (change.before[(area, identity)], change.document['links'].get(identity)):
                if link is not None:
                    waiting[link['to']['card']] = None
    given = set(waiting)
    while waiting and ran < 10000:
        ran += 1
        identity = next(iter(waiting))
        del waiting[identity]
        card = change.document['cards'].get(identity)
        if card is None:
            continue
        links = [change.document['links'][name] for name in change.touching(identity)]
        settings = _chosen(change, card, links, measure)
        followed = _followed(change, dict(card, settings=settings), links, measure)
        settings = settings if followed is None else followed
        changed = settings != (card.get('settings') or {})
        if changed:
            change.put('cards', identity, dict(change.document['cards'][identity], settings=settings))
        if changed or identity in given:
            given.discard(identity)
            waiting.update(dict.fromkeys(link['to']['card'] for link in links
                                         if link['from']['card'] == identity and link['use'] in SHOWN))


def _loaded(text):
    document = json.loads(text)
    for area in AREAS:
        document.setdefault(area, {})
    document.setdefault('settings', {})
    return document


def _matches(document, patches):
    return all(_value(document, patch['area'], patch['id']) == patch['value'] for patch in patches)


SPENT = 'Later changes made everything this step changed different; it was dropped.'
# A card's versions and the version it shows go back together: one without the other could show a version it lacks.
TOGETHER = ('versions', 'current')


def _step_back(document, start, end, held=frozenset()):
    """The patches that take `document` from a change's `end` state back to its `start` (undo), or forward (redo, with the
    two swapped), and what they leave as it is now: (patches, skipped). Nothing a later change made is erased.

    A card both states hold goes back field by field, in the fields the change set: one that anyone changed since (the
    server filling in a finished version, an agent renaming it) stays as it is now; its versions and the version it shows
    count as one field. Any other entry goes back only while it is still as the change left it. A card and its entry in
    the recently removed cards go back together or not at all, and so do a card's versions and the versions the change
    put in or took out of the recently removed versions. A link goes back only to cards that are there afterwards, and
    the segments only when every card they name is. An entry in `held` ({(area, id)}) stays as it is, whatever it holds.
    `skipped` names each entry that stayed ({area, id}) or each field
    of a card that stayed ({area: 'cards', id, field})."""
    pairs = list(zip(start, end))
    plans = []
    for old, new in pairs:
        area, identity = new['area'], new['id']
        current = _value(document, area, identity)
        if (area, identity) in held:
            plans.append(dict(old=old, new=new, current=current, fields=None, back=False))
        elif area == 'cards' and isinstance(old['value'], dict) and isinstance(new['value'], dict) and isinstance(current, dict):
            was, then, now = (_without_results(value) for value in (old['value'], new['value'], current))
            fields = {name for name in set(was) | set(then) if was.get(name) != then.get(name)} - {'fit'}
            same_people = _with_unmet(now, _unmet(then))
            changed = {name for name in fields if same_people.get(name) != then.get(name)}
            if changed & set(TOGETHER):
                changed |= fields & set(TOGETHER)
            plans.append(dict(old=old, new=new, current=current, fields=fields, changed=changed, back=None))
        else:
            same = without_fit(current) == without_fit(new['value']) if area == 'cards' else current == new['value']
            plans.append(dict(old=old, new=new, current=current, fields=None, back=same))
    cards = {plan['new']['id']: plan for plan in plans if plan['new']['area'] == 'cards'}
    # The recently removed versions of a card that goes back field by field follow its versions, and its versions them.
    for plan in plans:
        if plan['new']['area'] != 'trash_versions':
            continue
        kept = plan['old']['value'] or plan['new']['value'] or {}
        card = cards.get(kept.get('card'))
        if card is None or card['fields'] is None:
            continue
        if not plan['back']:
            card['changed'] |= card['fields'] & set(TOGETHER)
    for plan in plans:
        if plan['new']['area'] != 'trash_versions':
            continue
        kept = plan['old']['value'] or plan['new']['value'] or {}
        card = cards.get(kept.get('card'))
        if card is not None and card['fields'] is not None and card['changed'] & set(TOGETHER):
            plan['back'] = False
    # A card and its entry in the recently removed cards: both or neither.
    removed = {plan['new']['id']: plan for plan in plans if plan['new']['area'] == 'trash'}
    for plan in plans:
        area, identity = plan['new']['area'], plan['new']['id']
        if area in ('cards', 'trash'):
            other = (removed if area == 'cards' else cards).get(identity)
            if other is not None and other['fields'] is None and plan['fields'] is None and not (plan['back'] and other['back']):
                plan['back'] = other['back'] = False
    patches, skipped = [], []
    for plan in plans:
        old, new, current = plan['old'], plan['new'], plan['current']
        if plan['fields'] is not None:
            for name in sorted(plan['changed']):
                skipped.append(dict(area='cards', id=new['id'], field=name))
            going = plan['fields'] - plan['changed']
            if not going:
                continue
            card = dict(current)
            for name in going:
                if name in old['value']:
                    card[name] = old['value'][name]
                else:
                    card.pop(name, None)
            if 'settings' in going and _unmet(old['value']) == _unmet(new['value']):
                card = _with_unmet(card, _unmet(current))
            if 'settings' in going and is_node(card):
                settings = _with_results(card, card.get('settings'), results(current))
                if settings is not None:
                    card['settings'] = settings
            patches.append(dict(new, value=card))
        elif plan['back']:
            patches.append(dict(new, value=old['value']))
        else:
            skipped.append(dict(area=new['area'], id=new['id']))
    # Links and segments only between cards that are there once the step is made; and a card the step would take away
    # stays while a link or a segment it does not change still needs it (one someone added to that card since).
    noted = {(item['area'], item['id'], item.get('field')) for item in skipped}

    def skip(area, identity):
        if (area, identity, None) not in noted:
            noted.add((area, identity, None))
            skipped.append(dict(area=area, id=identity))
    kept = list(patches)
    while True:
        there = set(document['cards'])
        for patch in kept:
            if patch['area'] == 'cards':
                (there.add if patch['value'] is not None else there.discard)(patch['id'])
        going = []
        for patch in kept:
            value = patch['value']
            if patch['area'] == 'links' and value is not None and not {value['from']['card'], value['to']['card']} <= there:
                skip('links', patch['id'])
            elif patch['area'] == 'segments' and any(card not in there for segment in value or [] for card in segment['cards']):
                skip('segments', None)
            else:
                going.append(patch)
        kept = going
        touched = {patch['id'] for patch in kept if patch['area'] == 'links'}
        links = [link for key, link in document['links'].items() if key not in touched]
        links += [patch['value'] for patch in kept if patch['area'] == 'links' and patch['value'] is not None]
        segments = next((patch['value'] for patch in kept if patch['area'] == 'segments'), document['segments'])
        needed = {end for link in links for end in (link['from']['card'], link['to']['card'])}
        needed |= {card for segment in segments or [] for card in segment['cards']}
        staying = {patch['id'] for patch in kept if patch['area'] == 'cards' and patch['value'] is None
                   and patch['id'] in document['cards'] and patch['id'] in needed}
        if not staying:
            return kept, skipped
        for identity in staying:
            skip('cards', identity)
            if any(patch['area'] == 'trash' and patch['id'] == identity for patch in kept):
                skip('trash', identity)
        kept = [patch for patch in kept if not (patch['area'] in ('cards', 'trash') and patch['id'] in staying)]


def held_texts(path):
    """The text of every stored document, snapshot and logged change in the canvas file, for the private-file cleanup:
    a file a card names, now, in the recently removed cards, in a snapshot or in what undo can bring back, is in use.
    A missing file holds nothing; one that cannot be read raises OSError, so the cleanup keeps everything."""
    path = Path(path)
    if not path.exists():
        return []
    from .compatibility import _read_uri
    try:
        db = sqlite3.connect(_read_uri(path), uri=True, timeout=10)
        try:
            return [row[0] for row in db.execute('SELECT document FROM canvases UNION ALL SELECT document FROM snapshots '
                                                 'UNION ALL SELECT operations FROM operations UNION ALL SELECT inverse FROM operations '
                                                 'UNION ALL SELECT after FROM operations')]
        finally:
            db.close()
    except sqlite3.Error as error:
        raise OSError('The canvas file could not be read.') from error


# The store --------------------------------------------------------------------------------------------------
def write_over_earlier(path):
    """Once: earlier versions gave up the pages of words changed or deleted without writing over them, so they still stand
    in the file. By a connection of its own, which nobody can write beside: only while no canvas is open (the caller sees to
    that). Returns None when there is nothing to do any more, else whether it was done now: a disk without room for it, or
    someone at work, leaves it for another time."""
    path = Path(path)
    if not path.is_file():
        return None
    db = sqlite3.connect(str(path), timeout=0, isolation_level=None)
    try:
        if db.execute('PRAGMA user_version').fetchone()[0] >= WRITTEN_OVER:
            return None
        # The new copy is made in the system's temporary folder, which may be on another disk, and goes through the log.
        if any(shutil.disk_usage(folder).free < 3 * path.stat().st_size + 2**30 for folder in (path.parent, tempfile.gettempdir())):
            return False
        db.execute('VACUUM')
        db.execute('PRAGMA user_version = %d' % WRITTEN_OVER)
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchall()
        return True
    except (sqlite3.OperationalError, OSError):
        return False
    finally:
        db.close()


class CanvasStore:
    """All canvases of one installation in one SQLite file. Safe to share between threads of one process."""

    def __init__(self, path, *, clock=time.time, held_dir=None, measure=None, later=False):
        self.path, self.clock = Path(path), clock
        self.measure = measure                           # the size of an uploaded file as it is shown (_follow_first)
        # Where each canvas lists the private files it names, as a plain record the cleanup of any version reads
        # (output/FreeVideo/.canvas): after going back to a version that cannot read this file, those files stay.
        self.held_dir = Path(held_dir) if held_dir is not None else None
        self.held = {}
        self.lock = threading.RLock()
        # The parsed document of each canvas this process last wrote, with its revision. Changes apply to it in place
        # and a failed change drops it, so a change costs one serialisation rather than a parse as well.
        self.parsed = {}
        self.forgetting = None
        if not later:
            self.db

    @functools.cached_property
    def db(self):
        """The database, opened at the first use: a disk that is full at the start may have room later (`later`)."""
        with self.lock:
            if 'db' in self.__dict__:       # opened by another thread meanwhile
                return self.__dict__['db']
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(str(self.path), timeout=10, isolation_level=None, check_same_thread=False)
            try:
                self._prepare(db)
            except BaseException:
                db.close()
                raise
            self.__dict__['db'] = db
            return db

    @staticmethod
    def _prepare(db):
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA synchronous=FULL')
        db.execute('PRAGMA busy_timeout=10000')
        db.execute('PRAGMA secure_delete=ON')      # each change gives up the page of the words before it: written over
        db.executescript('''
            CREATE TABLE IF NOT EXISTS canvases (
                id TEXT PRIMARY KEY, project TEXT, episode TEXT, title TEXT, revision INTEGER NOT NULL,
                document TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL, snapshot_at REAL NOT NULL,
                snapshot_revision INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS operations (
                canvas TEXT NOT NULL, revision INTEGER NOT NULL, key TEXT NOT NULL, digest TEXT NOT NULL,
                kind TEXT NOT NULL, by TEXT, at REAL NOT NULL, operations TEXT NOT NULL, inverse TEXT NOT NULL,
                after TEXT NOT NULL, undone INTEGER NOT NULL DEFAULT 0, target INTEGER,
                PRIMARY KEY (canvas, revision), UNIQUE (canvas, key));
            CREATE TABLE IF NOT EXISTS snapshots (
                canvas TEXT NOT NULL, revision INTEGER NOT NULL, kind TEXT NOT NULL, at REAL NOT NULL,
                document TEXT NOT NULL, cards INTEGER NOT NULL, PRIMARY KEY (canvas, kind, revision));
            -- Undo or redo steps found spent (nothing could go back), by the key they were asked with: the same key
            -- again answers the same refusal instead of taking back the step before.
            CREATE TABLE IF NOT EXISTS spent (
                canvas TEXT NOT NULL, key TEXT NOT NULL, digest TEXT NOT NULL, revision INTEGER NOT NULL,
                target INTEGER NOT NULL, PRIMARY KEY (canvas, key));
            -- What the page's canvas list needs beside the canvas itself (a table of its own: a version that does not
            -- know it reads the same file as before). number: the N of the default name "Canvas N" of a canvas with no
            -- title of its own (null: it has a title, or the page names it itself); deleted_at: when it went to Recently
            -- deleted, null while it is in the list; cover: the reference of the picture that stands for it, worked out
            -- for cover_revision.
            CREATE TABLE IF NOT EXISTS canvas_meta (
                canvas TEXT PRIMARY KEY, number INTEGER, deleted_at REAL, cover TEXT, cover_revision INTEGER);
            -- Which sentence of the person's an assistant's change was made for (TURN), and the steps that took the
            -- sentence's changes back or made them again; kind: change, undo or redo. A table of its own, as above.
            CREATE TABLE IF NOT EXISTS turns (
                canvas TEXT NOT NULL, revision INTEGER NOT NULL, turn TEXT NOT NULL, kind TEXT NOT NULL,
                PRIMARY KEY (canvas, revision, turn));
            CREATE INDEX IF NOT EXISTS turns_by_name ON turns (canvas, turn, revision);
            -- What another device wrote (canvas_origin), whatever canvas says it.
            CREATE TABLE IF NOT EXISTS device_words (mark BLOB PRIMARY KEY) WITHOUT ROWID;
            -- The words of the parts of a card's video that were changed by hand (canvas_sent). Not in the card: written
            -- by FreeVideo there, they would keep the person's last change of its settings from being undone.
            CREATE TABLE IF NOT EXISTS part_words (canvas TEXT NOT NULL, card TEXT NOT NULL, words TEXT NOT NULL, PRIMARY KEY (canvas, card));
            -- The joins that wait for their videos or are being made (canvas_join.Joins), so that a restart goes on with
            -- them: the key their film is put down with, whose they are, and how often making one began. A table of its
            -- own, as above.
            CREATE TABLE IF NOT EXISTS joins (
                canvas TEXT NOT NULL, card TEXT NOT NULL, key TEXT NOT NULL, turn TEXT, by TEXT,
                began INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (canvas, card));
        ''')
        # A version from before this table that deletes a canvas for good leaves these words behind.
        gone = 'canvas NOT IN (SELECT id FROM canvases)'
        try:
            if db.execute(f'SELECT 1 FROM part_words WHERE {gone} LIMIT 1').fetchone():
                db.execute(f'DELETE FROM part_words WHERE {gone}')
        except sqlite3.OperationalError:    # no room, or someone writing: the next start does it
            pass

    @property
    def origins(self):
        return canvas_origin.Origins(self.db)

    def close(self):
        if self.forgetting is not None:
            self.forgetting.join(30)
        with self.lock:
            if 'db' in self.__dict__:
                self.db.close()

    def _record(self, write, named):
        """Make `write` durable and claim the files `named` names as one step, so a private-file cleanup that read the
        canvases before cannot remove one of them in between."""
        from . import private_store
        from .private_refs import uses
        text = _dumps(named)
        with private_store.LOCK:
            write()
            private_store.claim(uses(text))

    # The record of held files -----------------------------------------------------------------------------
    def _write_held(self, identity, texts):
        path = self.held_dir / f'{identity}.json'
        record = dict(canvas=identity, note='Files this canvas names (its cards, removed cards and versions, snapshots and '
                                            'undo); FreeVideo keeps them while this record lists them.', held=sorted(texts))
        self.held_dir.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f'.{identity}.{secrets.token_hex(4)}.tmp')
        try:
            with temporary.open('w', encoding='utf-8') as stream:
                stream.write(json.dumps(record, ensure_ascii=False, indent=1))
                stream.flush()
                os.fsync(stream.fileno())
            shared_file.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        self.held[identity] = set(texts)

    def _note_held(self, identity, result):
        """After a commit: add what the change named to the canvas's record, rewriting it only when something is new.
        The record only grows here; rebuild_held() makes it exact again."""
        if self.held_dir is None:
            return
        from .private_refs import token_texts
        try:
            found = token_texts(_dumps(result['patches']))
            if identity not in self.held:
                self.held[identity] = self._read_held(identity)
            if not found <= self.held[identity]:
                self._write_held(identity, self.held[identity] | found)
        except Exception:
            # The change is saved either way; this version's cleanup reads the canvas file itself.
            import logging
            logging.getLogger(__name__).warning('[FreeVideo] The list of files a canvas uses could not be saved.', exc_info=True)

    def _read_held(self, identity, unread=()):
        try:
            return set(json.loads((self.held_dir / f'{identity}.json').read_text(encoding='utf-8'))['held'])
        except (OSError, ValueError, KeyError, TypeError):
            return None if unread is None else set(unread)

    def rebuild_held(self):
        """Make every canvas's record list exactly what it names now, in its trash, snapshots and undo."""
        if self.held_dir is None:
            return
        from .private_refs import token_texts
        with self.lock:
            rows = self.db.execute('SELECT id, document FROM canvases UNION ALL SELECT canvas, document FROM snapshots '
                                   'UNION ALL SELECT canvas, operations || inverse || after FROM operations').fetchall()
        found = {}
        for identity, text in rows:
            found.setdefault(identity, set()).update(token_texts(text))
        for identity, texts in found.items():
            with self.lock:
                # One that says so already is left alone: this runs at every start, for every canvas.
                if self._read_held(identity, unread=None) == texts:
                    self.held[identity] = texts
                else:
                    self._write_held(identity, texts)

    # Reads ------------------------------------------------------------------------------------------------
    def list(self, project=None, *, deleted=False):
        """The canvases in the list (newest change first), or with deleted=True those in Recently deleted (latest
        deleted first). Each: id, project, episode, title (null: the page shows its default name from `number`),
        number, revision, created_at, updated_at, bytes, deleted_at, cover (the reference of the picture that stands
        for it, or null)."""
        sql = ('SELECT c.id, c.project, c.episode, c.title, c.revision, c.created_at, c.updated_at, length(c.document), '
               'm.number, m.deleted_at, m.cover, m.cover_revision FROM canvases c JOIN canvas_meta m ON m.canvas = c.id '
               'WHERE m.deleted_at IS ' + ('NOT NULL' if deleted else 'NULL') + (' AND c.project = ?' if project else '') +
               ' ORDER BY ' + ('m.deleted_at' if deleted else 'c.updated_at') + ' DESC')
        # The connection is shared: without the lock this could read another thread's change before it commits.
        with self.lock:
            self._numbered()
            self._expire()
            rows = self.db.execute(sql, (project,) if project else ()).fetchall()
            found = []
            for r in rows:
                cover = r[10] if r[11] == r[4] else self._cover(r[0], r[4])
                found.append(dict(id=r[0], project=r[1], episode=r[2], title=r[3], revision=r[4], created_at=r[5],
                                  updated_at=r[6], bytes=r[7], number=r[8], deleted_at=r[9], cover=cover or None))
        return found

    # Many canvases, each its own --------------------------------------------------------------------------
    def _numbered(self):
        """Give every canvas that has no record yet one (canvases made before this existed, or by an older version):
        a canvas without a title of its own gets the smallest number no canvas in the list uses, oldest first, so the
        ones the page used to call "Episode N" become Canvas 1, 2, ... in the order they were made."""
        missing = self.db.execute('SELECT id, title FROM canvases WHERE id NOT IN (SELECT canvas FROM canvas_meta) '
                                  'ORDER BY created_at, id').fetchall()
        if not missing:
            return
        # One row at a time, each its own step: nothing here changes a document, and a row lost to a crash is made again
        # the next time the list is read.
        for identity, title in missing:
            number = None if title or identity in OWN_NAME else self._free_number()
            self.db.execute('INSERT OR IGNORE INTO canvas_meta (canvas, number) VALUES (?, ?)', (identity, number))

    def _free_number(self):
        """The smallest number no canvas in the list has (those in Recently deleted do not hold theirs)."""
        used = {row[0] for row in self.db.execute('SELECT number FROM canvas_meta WHERE number IS NOT NULL AND deleted_at IS NULL')}
        number = 1
        while number in used:
            number += 1
        return number

    def _cover(self, identity, revision):
        """The picture that stands for a canvas: the first card in reading order that shows one (its current version's
        object, else its own). Worked out once per revision and kept."""
        revision_, text, *_ = self._row(identity)
        cards = sorted(_loaded(text)['cards'].values(), key=lambda c: (c['rect']['y'], c['rect']['x'], c['id']))

        def shown(card):
            return next((v.get('ref') for v in card.get('versions', ()) if v['id'] == card.get('current')), None) or card.get('ref')
        # What was made (a shot, a picture, a clip of the user's) before a character's face.
        found = next((shown(c) for kinds in (('shot', 'image', 'media'), ('cast',)) for c in cards if c.get('type') in kinds and shown(c)), None)
        self.db.execute('UPDATE canvas_meta SET cover = ?, cover_revision = ? WHERE canvas = ?', (found, revision_, identity))
        return found

    def _expire(self):
        """Canvases that have been in Recently deleted for TRASH_DAYS go for good."""
        cutoff = self.clock() - TRASH_DAYS * 86400
        for (identity,) in self.db.execute('SELECT canvas FROM canvas_meta WHERE deleted_at IS NOT NULL AND deleted_at < ?',
                                           (cutoff,)).fetchall():
            self._erase(identity)

    # Every table that may hold a canvas's words, with what is in it; the assistant's are canvas_proposals' own.
    _WORDS = (('canvases', 'id', ('document',)), ('operations', 'canvas', ('operations', 'inverse', 'after')),
              ('snapshots', 'canvas', ('document',)), ('part_words', 'canvas', ('words',)),
              ('canvas_version_own', 'canvas', ('own',)))
    _MADE = ('canvas_version_inputs', 'canvas_version_own')     # canvas_inputs' own, there once a canvas was run
    _ASSIST = ('assist_proposals', 'assist_steps', 'assist_spent', 'assist_version_cast', 'assist_cast_kept')

    def _erase(self, identity):
        with self.lock:
            there = {name for name, in self.db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            texts = [text for table, column, words in self._WORDS if table in there
                     for row in self.db.execute(f"SELECT {', '.join(words)} FROM {table} WHERE {column} = ?", (identity,)) for text in row]
            self.db.execute('BEGIN IMMEDIATE')
            try:
                for table, column in (('canvases', 'id'), ('operations', 'canvas'), ('snapshots', 'canvas'),
                                      ('spent', 'canvas'), ('canvas_meta', 'canvas'), ('turns', 'canvas'), ('part_words', 'canvas'),
                                      ('joins', 'canvas'),
                                      *((table, 'canvas') for table in (*self._ASSIST, *self._MADE) if table in there)):
                    self.db.execute(f'DELETE FROM {table} WHERE {column} = ?', (identity,))
                self.db.execute('COMMIT')
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute('ROLLBACK')
                raise
            # In a large library this reads for seconds: beside the work on other canvases, never holding it up.
            self.forgetting = threading.Thread(target=self._forget, args=(texts, self.forgetting), name='freevideo-canvas-forget', daemon=True)
            self.forgetting.start()
            self.parsed.pop(identity, None)
            self.held.pop(identity, None)
            if self.held_dir is not None:
                try:
                    (self.held_dir / f'{identity}.json').unlink()
                except OSError:
                    pass

    def _forget(self, texts, earlier):
        """After a canvas went for good: the English kept of `texts`, where no other canvas has them, and what the log
        beside the database still holds. By a connection of its own, which holds up nobody's writing."""
        from . import prompt_english
        if earlier is not None:
            earlier.join()
        try:
            db = sqlite3.connect(str(self.path), timeout=1, isolation_level=None)
            try:
                there = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}

                def elsewhere(said):
                    left = set(said)
                    for table, _, words in self._WORDS:
                        if table not in there:
                            continue
                        for row in db.execute(f"SELECT {', '.join(words)} FROM {table}"):
                            left -= {text for text in left if any(text in document for document in row)}
                            if not left:
                                return set(said)
                    return set(said) - left
                prompt_english.memory().forget(texts, elsewhere)
                db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchall()        # someone reading: a later one does it
            finally:
                db.close()
        except sqlite3.Error:
            pass

    def _meta(self, identity):
        """(number, deleted_at) of a canvas that exists."""
        self._row(identity)
        self._numbered()
        return self.db.execute('SELECT number, deleted_at FROM canvas_meta WHERE canvas = ?', (identity,)).fetchone()

    def rename(self, identity, title):
        """Name a canvas (any name, the same as another's too); null or only spaces gives it back its default name "Canvas N".
        Returns {id, title}. The canvas's change time stays: a name is not an edit of what is on it."""
        if title is not None and not isinstance(title, str):
            raise _invalid('/title', 'text, or null for the default name')
        title = (title or '').strip() or None
        if title is not None and len(title) > TITLE_MOST:
            raise _invalid('/title', f'at most {TITLE_MOST} characters')
        with self.lock:
            number, _ = self._meta(identity)
            if canvas_origin.wrote():
                self.origins.add([title])
            self.db.execute('UPDATE canvases SET title = ? WHERE id = ?', (title, identity))
            if title is None and number is None and identity not in OWN_NAME:
                self.db.execute('UPDATE canvas_meta SET number = ? WHERE canvas = ?', (self._free_number(), identity))
        return dict(id=identity, title=title)

    def delete(self, identity):
        """Move a canvas to Recently deleted (asked again: the first time stays); recover() puts it back. Its cards,
        objects and works are not touched. When it was the last one in the list an empty canvas is made, so the page
        always has one to open. Returns {id, deleted_at, created} (created: the new canvas's id or null)."""
        with self.lock:
            number, deleted_at = self._meta(identity)
            if deleted_at is None:
                deleted_at = self.clock()
                self.db.execute('UPDATE canvas_meta SET deleted_at = ? WHERE canvas = ?', (deleted_at, identity))
            left = self.db.execute('SELECT COUNT(*) FROM canvas_meta WHERE deleted_at IS NULL').fetchone()[0]
            created = self.create()['id'] if left == 0 else None
        return dict(id=identity, deleted_at=deleted_at, created=created)

    def recover(self, identity):
        """Put a canvas in Recently deleted back in the list (one that is in the list stays). Returns {id, number}."""
        with self.lock:
            self._expire()
            number, deleted_at = self._meta(identity)
            if deleted_at is not None:
                # Its number may have been given away while it waited: then the smallest number the list does not use.
                if number is not None and self.db.execute('SELECT 1 FROM canvas_meta WHERE number = ? AND deleted_at IS NULL',
                                                          (number,)).fetchone():
                    number = self._free_number()
                    self.db.execute('UPDATE canvas_meta SET number = ? WHERE canvas = ?', (number, identity))
                self.db.execute('UPDATE canvas_meta SET deleted_at = NULL WHERE canvas = ?', (identity,))
        return dict(id=identity, number=number)

    def erase(self, identity):
        """Remove a canvas in Recently deleted for good. A canvas in the list is refused."""
        with self.lock:
            number, deleted_at = self._meta(identity)
            if deleted_at is None:
                raise CanvasError('invalid', 'Only a canvas in Recently deleted can be removed for good.', path='/id')
            self._erase(identity)
        return dict(id=identity)

    def copy(self, identity, title=None, *, without=()):
        """A second canvas with everything on this one: its cards, links, groups, notes and settings (the objects the
        cards point to are shared, not copied); `without`: references a copy leaves out (the creations still being made).
        Not in the project or episode of the first. Returns {id, revision}."""
        found = self.get(identity)
        title = _field('title', title, '/title')
        document = json.loads(_dumps(found['document']))
        left_out = set(without)
        from .canvas_bridge import own_card
        document['cards'] = {name: own_card(_no_rewrite(card)) for name, card in document['cards'].items()}
        for card in document['cards'].values():
            if card.get('ref') in left_out:
                del card['ref']
            versions = card.get('versions')
            if versions and any(v.get('ref') in left_out for v in versions):
                card['versions'] = [v for v in versions if v.get('ref') not in left_out]
                if card.get('current') not in {v['id'] for v in card['versions']}:
                    card.pop('current', None)
                    if card['versions']:
                        card['current'] = card['versions'][-1]['id']
        made = self.create(title=title, document=document, copied=True)
        settings = found['document'].get('settings')
        if settings:
            result = self.apply(made['id'], made['revision'], 'copy.settings', [dict(op='settings', set=settings)], by='server')
            return dict(id=made['id'], revision=result['revision'])
        return made

    def _document(self, identity):
        """(revision, document) for a change: the kept copy while the file still has its revision."""
        row = self.db.execute('SELECT revision FROM canvases WHERE id = ?', (identity,)).fetchone()
        if row is None:
            raise CanvasError('not_found', 'The canvas does not exist.')
        kept = self.parsed.get(identity)
        if kept is None or kept[0] != row[0]:
            revision, text, *_ = self._row(identity)
            kept = self.parsed[identity] = (revision, _loaded(text))
        return kept

    def _change(self, identity, change, work):
        """Run `work` on the kept document; on any failure forget the copy, so the next change reads the file again."""
        try:
            return work()
        except BaseException:
            self.parsed.pop(identity, None)
            raise

    def _row(self, identity):
        row = self.db.execute('SELECT revision, document, project, episode, title FROM canvases WHERE id = ?', (identity,)).fetchone()
        if row is None:
            raise CanvasError('not_found', 'The canvas does not exist.')
        return row

    def get(self, identity):
        with self.lock:
            revision, document, project, episode, title = self._row(identity)
            meta = self.db.execute('SELECT number, deleted_at FROM canvas_meta WHERE canvas = ?', (identity,)).fetchone()
        return dict(id=identity, project=project, episode=episode, title=title, revision=revision,
                    document=as_used(_loaded(document)), number=meta[0] if meta else None, deleted_at=meta[1] if meta else None)

    def from_devices(self, value):
        """Whether any text in `value` was written on a canvas by another device."""
        texts = canvas_origin.every(value)
        with self.lock:
            return bool(self.origins.known(texts))

    def part_words(self, identity):
        """{card: the words of its video's parts that were changed by hand} (canvas_sent.kept)."""
        with self.lock:
            rows = self.db.execute('SELECT card, words FROM part_words WHERE canvas = ?', (identity,)).fetchall()
        return {card: json.loads(words) for card, words in rows}

    def keep_part_words(self, identity, card, words):
        """Keeps them for a card, and lets go of those of cards the canvas has no more."""
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                _, document = self._document(identity)
                gone = [(identity, other) for other, in self.db.execute('SELECT card FROM part_words WHERE canvas = ?', (identity,))
                        if other not in document['cards'] and other not in document['trash']]
                self.db.executemany('DELETE FROM part_words WHERE canvas = ? AND card = ?', gone)
                if card in document['cards']:
                    self.db.execute('INSERT OR REPLACE INTO part_words VALUES (?, ?, ?)', (identity, card, _dumps(words)))
                self.db.execute('COMMIT')
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute('ROLLBACK')
                raise

    def device_wrote(self, texts):
        """Remember `texts` as another device's."""
        with self.lock:
            self.origins.add(texts)

    def edit_changed(self, before, after, *, device, own, kept):
        """See canvas_origin.edit; the edits themselves are files of their own."""
        with self.lock:
            if not device and not self.origins.any():
                return
            before, after = canvas_origin.places(before), canvas_origin.places(after)
            if device:
                self.origins.add(self.origins.new(before, after))
            elif own or kept:
                self.origins.rewritten(before, after, own)

    def listed(self, identity):
        """Refuse a canvas in Recently deleted as one that is not there: what is done on it would go with it when its days
        are over. Everything on it is kept, and recover() opens it again."""
        with self.lock:
            row = self.db.execute('SELECT deleted_at FROM canvas_meta WHERE canvas = ?', (identity,)).fetchone()
        if row is not None and row[0] is not None:
            raise CanvasError('not_found', 'The canvas does not exist.')

    # Joins not over yet (canvas_join) -----------------------------------------------------------------------
    def keep_join(self, identity, card, key, *, turn, by):
        with self.lock:
            self.db.execute('INSERT OR REPLACE INTO joins (canvas, card, key, turn, by) VALUES (?, ?, ?, ?, ?)', (identity, card, key, turn, by))

    def began_join(self, identity, card):
        with self.lock:
            self.db.execute('UPDATE joins SET began = began + 1 WHERE canvas = ? AND card = ?', (identity, card))

    def drop_join(self, identity, card, key):
        with self.lock:     # its own row: another one may have been asked for on the card meanwhile
            self.db.execute('DELETE FROM joins WHERE canvas = ? AND card = ? AND key = ?', (identity, card, key))

    def kept_joins(self):
        with self.lock:
            rows = self.db.execute('SELECT canvas, card, key, turn, by, began FROM joins ORDER BY rowid').fetchall()
        return [dict(zip(('canvas', 'card', 'key', 'turn', 'by', 'began'), row)) for row in rows]

    def uses(self, ref):
        """Whether a card of any canvas names the object `ref`."""
        with self.lock:
            return self.db.execute('SELECT 1 FROM canvases WHERE instr(document, ?) LIMIT 1', (_dumps(ref),)).fetchone() is not None

    def since(self, identity, cursor):
        """Changes after `cursor`, or the whole document when the log no longer reaches back that far."""
        with self.lock:
            revision, document, *_ = self._row(identity)
            if not isinstance(cursor, int) or cursor > revision or cursor < 0:
                return dict(type='reset', revision=revision, document=as_used(_loaded(document)))
            rows = self.db.execute('SELECT revision, kind, key, by, after FROM operations WHERE canvas = ? AND revision > ? '
                                   'ORDER BY revision', (identity, cursor)).fetchall()
        if len(rows) != revision - cursor:
            return dict(type='reset', revision=revision, document=as_used(_loaded(document)))
        return dict(type='changes', revision=revision,
                    changes=[dict(revision=r[0], kind=r[1], key=r[2], by=r[3], patches=json.loads(r[4])) for r in rows])

    def keyed(self, identity, prefix, *, limit=50):
        """The changes still in the log whose key starts with `prefix`, oldest first: how a writer that adds its own
        suffix to a key (a digest of what it asked) finds what it did before, whatever the revision since."""
        if not isinstance(prefix, str) or not KEY.match(prefix):
            raise _invalid('/prefix', 'the start of an idempotency key: 1-128 letters, digits, ., :, - or _')
        with self.lock:
            self._row(identity)
            # Keys are ASCII letters, digits and . : - _, all below DEL: [prefix, prefix + DEL) is exactly that prefix.
            rows = self.db.execute('SELECT key, revision, by, kind, after FROM operations WHERE canvas = ? AND key >= ? AND key < ? '
                                   'ORDER BY revision LIMIT ?', (identity, prefix, prefix + '\x7f', limit)).fetchall()
        return [dict(key=r[0], revision=r[1], by=r[2], kind=r[3], patches=json.loads(r[4])) for r in rows]

    def history(self, identity):
        """Snapshots newest first; `id` ('auto-120', 'daily-87') names one for snapshot() and restore_snapshot()."""
        with self.lock:
            self._row(identity)
            rows = self.db.execute('SELECT revision, kind, at, cards, length(document) FROM snapshots WHERE canvas = ? '
                                   'ORDER BY at DESC, revision DESC', (identity,)).fetchall()
        return [dict(id=f'{r[1]}-{r[0]}', revision=r[0], kind=r[1], auto=r[1] == 'auto', at=r[2], cards=r[3], bytes=r[4]) for r in rows]

    def snapshot(self, identity, snapshot):
        kind, _, revision = snapshot.partition('-') if isinstance(snapshot, str) else ('', '', '')
        if kind not in ('auto', 'daily') or not revision.isdigit() or len(revision) > 18:
            raise _invalid('/snapshot', 'a snapshot id from the history, such as auto-120')
        with self.lock:
            self._row(identity)
            row = self.db.execute('SELECT document FROM snapshots WHERE canvas = ? AND revision = ? AND kind = ?',
                                  (identity, int(revision), kind)).fetchone()
        if row is None:
            raise CanvasError('not_found', 'The snapshot does not exist.')
        document = json.loads(row[0])
        for area in AREAS:
            document.setdefault(area, {})
        document.setdefault('settings', {})
        return document

    # Writes -----------------------------------------------------------------------------------------------
    def create(self, *, project=None, episode=None, title=None, identity=None, document=None, copied=False):
        """copied: the document is what another canvas says, written there and not now."""
        identity = _identity(identity, '/id') if identity is not None else 'c' + secrets.token_hex(8)
        title = _field('title', title, '/title')
        for name, value in (('project', project), ('episode', episode)):
            if value is not None:
                _identity(value, '/' + name)
        initial = empty_document()
        if document is not None:
            initial = self._imported(document)
        text = _stored(initial)
        now = self.clock()
        with self.lock:
            try:
                if canvas_origin.wrote():
                    self.origins.add([title, *(() if copied else canvas_origin.words([*initial['cards'].values(), *initial['notes'].values(),
                                                                                    initial['segments'], initial['settings']]))])
                self._record(lambda: self.db.execute('INSERT INTO canvases VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, 0)',
                                                     (identity, project, episode, title, text, now, now, now)), initial)
            except sqlite3.IntegrityError:
                raise _invalid('/id', 'an id no other canvas uses') from None
            self._note_held(identity, dict(patches=initial))
            self._numbered()
        return dict(id=identity, revision=0)

    def _imported(self, document):
        """A whole document from an import, checked the same way operations check each piece."""
        if not isinstance(document, dict):
            raise _invalid('/document', 'a canvas document')
        change = _Change(empty_document(), self.clock())
        cards = document.get('cards', {})
        cards = list(cards.values()) if isinstance(cards, dict) else cards
        links = document.get('links', {})
        links = list(links.values()) if isinstance(links, dict) else links
        if not isinstance(cards, list) or not isinstance(links, list):
            raise _invalid('/document', 'cards and links as lists or objects')
        segments = document.get('segments') or []
        if not isinstance(segments, list):
            raise _invalid('/document/segments', 'a list of segments')
        notes = document.get('notes') or []
        notes = list(notes.values()) if isinstance(notes, dict) else notes
        if not isinstance(notes, list):
            raise _invalid('/document/notes', 'annotations as a list or an object')
        for area, kind, field, items in (('cards', 'add', 'card', [_stored_only(c) for c in cards]), ('links', 'link', 'link', links),
                                         ('segments', 'group', 'segment', segments), ('notes', 'add_note', 'note', notes)):
            for index, item in enumerate(items):
                path = f'/document/{area}/{index}'
                try:
                    _apply(change, {'op': kind, field: item}, path, imported=True)
                except CanvasError as error:
                    # The operation's own field name is not part of the document's path.
                    if error.path and error.path.startswith(f'{path}/{field}'):
                        error.path = path + error.path[len(f'{path}/{field}'):]
                    raise
        for identity, card in change.document['cards'].items():
            if results(card):
                card['settings'] = _with_results(card, card['settings'], _results(results(card), f'/document/cards/{identity}/settings', cards=change.document['cards']))
                _mark_words(change, card)
        _consistent(change)
        return change.document

    def apply(self, identity, base_revision, key, operations, *, by=None, engine=False):
        """Apply all `operations` to `base_revision`, or none. Returns {revision, key, by, patches, replayed}.
        `engine`: the operations are the engine's own and may write what a plugin's node made; never set for operations
        that came from a page, an assistant or a file.

        base_revision None applies to whatever the canvas holds now: only for FreeVideo's own bookkeeping (by='server',
        such as a finished job's version becoming its saved work), never for a change someone made looking at the canvas.
        A key is remembered while its change is in the log (the newest KEEP_OPERATIONS changes): a page's retry also
        names its revision, so an older key comes back as stale_revision, but a base_revision None change sent again
        after that many later changes applies again; such keys name what they do (server.job.<id>), so applying one
        again sets the same values."""
        if not isinstance(key, str) or not KEY.match(key):
            raise _invalid('/key', 'an idempotency key of 1-128 letters, digits, ., :, - or _')
        _operations(operations, engine=engine)
        if base_revision is not None and (isinstance(base_revision, bool) or not isinstance(base_revision, int)):
            raise _invalid('/base_revision', 'the revision the change was based on')
        digest = _digest(dict(base=base_revision, ops=operations))
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                replay = self._replay(identity, key, digest)
                if replay is not None:
                    self.db.execute('ROLLBACK')
                    return replay
                if by != 'server':       # FreeVideo's own bookkeeping goes on: a recovered canvas names its saved works
                    self.listed(identity)
                revision, document = self._document(identity)
                if base_revision is not None and base_revision != revision:
                    raise CanvasError('stale_revision', 'The canvas changed since this change was made.', revision=revision)
                now = self.clock()
                change = _Change(document, now)

                def work():
                    for index, operation in enumerate(operations):
                        _apply(change, operation, f'/operations/{index}')
                    _consistent(change)
                    try:
                        _dumps(operations)  # the log keeps them as sent: a field no operation reads must be JSON too
                    except (ValueError, TypeError, RecursionError):
                        raise _invalid('/operations', 'JSON values only: finite numbers, text, true, false, null, lists and '
                                                      'objects') from None
                    result = self._commit(identity, revision, change, key, digest, 'layout' if layout(operations) else 'change',
                                          by, operations, now)
                    self._record(lambda: self.db.execute('COMMIT'), result['patches'])
                    self._note_held(identity, result)
                    return result
                return self._change(identity, change, work)
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute('ROLLBACK')
                raise

    def set_place(self, identity, *, project, episode):
        """Record which project and episode a canvas belongs to (a canvas made on its own, joining a project later)."""
        for name, value in (('project', project), ('episode', episode)):
            if value is not None:
                _identity(value, '/' + name)
        with self.lock:
            self._row(identity)
            self.db.execute('UPDATE canvases SET project = ?, episode = ? WHERE id = ?', (project, episode, identity))

    def _replay(self, identity, key, digest):
        spent = self.db.execute('SELECT digest, revision FROM spent WHERE canvas = ? AND key = ?', (identity, key)).fetchone()
        if spent is not None:
            if spent[0] != digest:
                raise CanvasError('idempotency_conflict', 'This key was already used for a different change.')
            raise CanvasError('undo_blocked', SPENT, revision=spent[1], dropped=True)
        row = self.db.execute('SELECT digest, revision, by, after FROM operations WHERE canvas = ? AND key = ?',
                              (identity, key)).fetchone()
        if row is None:
            return None
        if row[0] != digest:
            raise CanvasError('idempotency_conflict', 'This key was already used for a different change.')
        return dict(revision=row[1], key=key, by=row[2], patches=json.loads(row[3]), replayed=True)

    def _commit(self, identity, revision, change, key, digest, kind, by, operations, now, target=None, turn=None):
        if kind == 'change':                             # undo puts back what was stored, or the step before would not fit
            _start_uploads(change)
            if by != 'server':                           # a production's own shots keep the frame it gave them
                _follow_first(change, self.measure)
                canvas_prompts.keep(change, by)
        document = change.document
        cutoff = now - TRASH_DAYS * 86400
        for area in ('trash', 'trash_versions'):
            for name, kept in list(document[area].items()):
                if kept['at'] < cutoff:
                    change.put(area, name, None)
        text = _stored(document)
        after, inverse = change.after(), change.inverse()
        if key.startswith(ENHANCED_KEY):                 # undone, its card has the words it had, and waits for nothing
            inverse = [dict(patch, value=_no_rewrite(patch['value'])) if patch['area'] == 'cards' else patch for patch in inverse]
        if kind == 'change' and not any(row.get('op') == 'restore_snapshot' for row in operations if isinstance(row, dict)):
            # What was there before says who wrote it already, so undo, redo and a version put back change nothing here.
            made = key.startswith(ENHANCED_KEY)
            own = made or by is None or by.lower() == 'server' or by.lower().startswith(('agent:', 'assistant'))
            self.origins.changed(change.before, {(patch['area'], patch.get('id')): patch['value'] for patch in after}, document,
                                 device=canvas_origin.wrote() and (made or by != 'server'), own=own)
        new = revision + 1
        self.db.execute('UPDATE canvases SET revision = ?, document = ?, updated_at = ? WHERE id = ?', (new, text, now, identity))
        self.db.execute('INSERT INTO operations (canvas, revision, key, digest, kind, by, at, operations, inverse, after, target) '
                        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                        (identity, new, key, digest, kind, by, now, _dumps(operations), _dumps(inverse), _dumps(after), target))
        if kind == 'change':
            # A new change ends what its author's redo could bring back.
            self.db.execute("UPDATE operations SET undone = 2 WHERE canvas = ? AND kind = 'change' AND undone = 1 AND by IS ?",
                            (identity, by))
        turn = turn if turn is not None else TURN.get() if kind == 'change' and not key.startswith(SAVED_KEY) else None
        if turn is not None:
            self.db.execute('INSERT INTO turns VALUES (?, ?, ?, ?)', (identity, new, turn, kind))
            if kind != 'change' and TURN.get() not in (None, turn):
                # An assistant took an earlier sentence back for this one: it is also something this one did.
                self.db.execute('INSERT INTO turns VALUES (?, ?, ?, ?)', (identity, new, TURN.get(), 'change'))
        self.db.execute('DELETE FROM operations WHERE canvas = ? AND revision <= ?', (identity, new - KEEP_OPERATIONS))
        # A sentence is forgotten with its last change: while one is left, the missing first ones say it is too old to undo.
        self.db.execute('DELETE FROM turns WHERE canvas = ? AND revision <= ? AND turn NOT IN '
                        '(SELECT turn FROM turns WHERE canvas = ? AND revision > ?)',
                        (identity, new - KEEP_OPERATIONS, identity, new - KEEP_OPERATIONS))
        self.db.execute('DELETE FROM spent WHERE canvas = ? AND revision <= ?', (identity, new - KEEP_OPERATIONS))
        self._snapshots(identity, new, text, now, len(document['cards']))
        self.parsed[identity] = (new, document)
        return dict(revision=new, key=key, by=by, patches=after, replayed=False)

    def _auto_snapshot(self, identity, revision, text, now, cards):
        self.db.execute('INSERT OR REPLACE INTO snapshots VALUES (?, ?, ?, ?, ?, ?)', (identity, revision, 'auto', now, text, cards))
        self.db.execute('UPDATE canvases SET snapshot_at = ?, snapshot_revision = ? WHERE id = ?', (now, revision, identity))
        self.db.execute("DELETE FROM snapshots WHERE canvas = ? AND kind = 'auto' AND revision NOT IN "
                        "(SELECT revision FROM snapshots WHERE canvas = ? AND kind = 'auto' ORDER BY at DESC, revision DESC LIMIT ?)",
                        (identity, identity, KEEP_AUTO_SNAPSHOTS))

    def _snapshots(self, identity, revision, text, now, cards):
        snapshot_at, = self.db.execute('SELECT snapshot_at FROM canvases WHERE id = ?', (identity,)).fetchone()
        if now - snapshot_at >= SNAPSHOT_EVERY:
            self._auto_snapshot(identity, revision, text, now, cards)
        day = time.strftime('%Y-%m-%d', time.localtime(now))
        last = self.db.execute("SELECT at FROM snapshots WHERE canvas = ? AND kind = 'daily' ORDER BY at DESC LIMIT 1",
                               (identity,)).fetchone()
        if last is None or time.strftime('%Y-%m-%d', time.localtime(last[0])) != day:
            self.db.execute('INSERT OR REPLACE INTO snapshots VALUES (?, ?, ?, ?, ?, ?)', (identity, revision, 'daily', now, text, cards))
        self.db.execute("DELETE FROM snapshots WHERE canvas = ? AND kind = 'daily' AND at < ?",
                        (identity, now - KEEP_DAILY_DAYS * 86400))

    # One sentence to an assistant, taken back whole ---------------------------------------------------------------
    def _turn_rows(self, identity, turn):
        if not isinstance(turn, str) or not TURN_NAME.match(turn):
            raise _invalid('/turn', 'a conversation and the number of the message in it, such as s1.12')
        return self.db.execute('SELECT revision, kind FROM turns WHERE canvas = ? AND turn = ? ORDER BY revision',
                               (identity, turn)).fetchall()

    @staticmethod
    def _turn_step(rows, redo):
        """The revisions the next undo (or redo) of a sentence takes back: its changes since it was last undone or made
        again, with the step that made it again; for redo, the undo itself. Empty when there is nothing to do."""
        marks = [index for index, (_, kind) in enumerate(rows) if kind != 'change']
        last = marks[-1] if marks else -1
        if redo:
            return [rows[last][0]] if marks and last == len(rows) - 1 and rows[last][1] == 'undo' else []
        return [revision for revision, kind in rows[last if marks and rows[last][1] == 'redo' else last + 1:]]

    def _turn_net(self, identity, revision, members):
        """What `members` (revisions) did together: ({entry: value before}, {entry: value they left}, entries someone else
        changed since), an entry being (area, id); None when the log no longer reaches back to the first of them."""
        rows = self.db.execute('SELECT revision, key, by, inverse, after FROM operations WHERE canvas = ? AND revision >= ? '
                               'ORDER BY revision', (identity, members[0])).fetchall()
        if len(rows) != revision - members[0] + 1:
            return None
        chosen, start, end, others = set(members), {}, {}, set()
        for number, key, by, inverse, after in rows:
            ours, saved = number in chosen, by == 'server' and key.startswith(SAVED_KEY)
            for old, new in zip(json.loads(inverse), json.loads(after)):
                entry = (new['area'], new['id'])
                if entry not in start:
                    if ours:
                        start[entry], end[entry] = old['value'], new['value']
                elif not ours and not saved:
                    others.add(entry)
                elif entry not in others:
                    # A second change of ours, or a finished version becoming its saved work.
                    end[entry] = new['value']
        return start, end, others

    def turns(self, identity, session):
        """The messages of one conversation that changed this canvas, newest first, by their number."""
        with self.lock:
            rows = self.db.execute('SELECT DISTINCT turn FROM turns WHERE canvas = ?', (identity,)).fetchall()
        found = [turn.rpartition('.') for turn, in rows]
        return sorted((int(number) for name, _, number in found if name == session), reverse=True)

    def turn(self, identity, turn):
        """What an assistant did to the canvas for one sentence: {turn, state, added, changed, removed, ran, undo, redo}.

        state: none (nothing yet), done or undone. added, changed, removed and ran are card ids, net: a card added and
        removed again for the same sentence is in none of them. They are null when the log no longer reaches back so
        far; undo and redo say whether that step can be made now."""
        with self.lock:
            revision, _ = self._document(identity)
            rows = self._turn_rows(identity, turn)
            changes = [number for number, kind in rows if kind == 'change']
            back, again = self._turn_step(rows, False), self._turn_step(rows, True)
            net = self._turn_net(identity, revision, changes) if changes else ({}, {}, set())
        answer = dict(turn=turn, state='none' if not changes else 'undone' if again else 'done', added=None, changed=None,
                      removed=None, ran=None, undo=bool(back) and net is not None, redo=bool(again) and net is not None)
        if net is None:
            return answer
        start, end, _ = net
        cards = {entry[1]: (start[entry], end[entry]) for entry in start if entry[0] == 'cards'}
        versions = lambda card: {item['id'] for item in card['versions']} if card else set()
        settled = lambda card: {name: value for name, value in card.items() if name not in TOGETHER}
        answer.update(added=[card for card, (old, new) in cards.items() if old is None and new is not None],
                      removed=[card for card, (old, new) in cards.items() if old is not None and new is None],
                      changed=[card for card, (old, new) in cards.items() if old and new and settled(old) != settled(new)],
                      ran=[card for card, (old, new) in cards.items() if new and versions(new) - versions(old)])
        return answer

    def undo_turn(self, identity, turn, key, *, by=None):
        """Take back everything an assistant changed for one sentence, as one step. A card someone else changed since stays
        as it is now, whole. Returns apply's answer with `kept`, the ids of those cards, and `gone`, the jobs whose versions
        went (absent when the same key was sent before). It needs no revision: what it may
        take back is worked out against the canvas as it is now."""
        return self._take_turn(identity, turn, key, by, redo=False)

    def redo_turn(self, identity, turn, key, *, by=None):
        """Make what undo_turn took back again, under the same rule."""
        return self._take_turn(identity, turn, key, by, redo=True)

    def _take_turn(self, identity, turn, key, by, *, redo):
        if not isinstance(key, str) or not KEY.match(key):
            raise _invalid('/key', 'an idempotency key of 1-128 letters, digits, ., :, - or _')
        kind = 'redo' if redo else 'undo'
        digest = _digest(dict(step=kind, turn=turn))
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                replay = self._replay(identity, key, digest)
                if replay is not None:
                    row = self.db.execute('SELECT operations FROM operations WHERE canvas = ? AND key = ?', (identity, key)).fetchone()
                    self.db.execute('ROLLBACK')
                    return dict(replay, kept=json.loads(row[0])[0]['kept'])
                self.listed(identity)
                revision, document = self._document(identity)
                members = self._turn_step(self._turn_rows(identity, turn), redo)
                if not members:
                    raise CanvasError('nothing_to_undo', 'There is nothing to redo.' if redo else 'There is nothing to undo.')
                net = self._turn_net(identity, revision, members)
                if net is None:
                    raise CanvasError('undo_blocked', 'It is too long ago to be taken back.', reason='too_old', revision=revision)
                patches, kept = _turn_back(document, *net)
                making = named_jobs(document)
                if not patches:
                    raise CanvasError('undo_blocked', SPENT, reason='changed_since', revision=revision)
                change = _Change(document, self.clock())

                def work():
                    for patch in patches:
                        change.patch(patch)
                    if any(patch['area'] == 'links' for patch in patches) and not _acyclic(change.document):
                        raise CanvasError('undo_blocked', 'Later links would make a card depend on itself.', reason='cycle',
                                          revision=revision)
                    result = self._commit(identity, revision, change, key, digest, kind, by, [dict(op=kind, turn=turn, kept=kept)],
                                          change.now, turn=turn)
                    self._record(lambda: self.db.execute('COMMIT'), result['patches'])
                    self._note_held(identity, result)
                    return dict(result, kept=kept, gone=sorted(making - named_jobs(change.document)))
                return self._change(identity, change, work)
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute('ROLLBACK')
                raise

    def undo(self, identity, base_revision, key, *, by=None, revision=None):
        """Take back the author's newest change, or (`revision`) that one of theirs, leaving their later ones."""
        return self._step(identity, base_revision, key, by, redo=False, chosen=revision)

    def taken_back(self, identity, prefix):
        """[(before, after)], the entries of each change whose key begins with `prefix` and that stands undone."""
        with self.lock:
            rows = self.db.execute("SELECT inverse, after FROM operations WHERE canvas = ? AND kind = 'change' AND undone IN (1, 2) "
                                   'AND substr(key, 1, ?) = ? ORDER BY revision', (identity, len(prefix), prefix)).fetchall()
        return [(json.loads(before), json.loads(after)) for before, after in rows]

    def redo(self, identity, base_revision, key, *, by=None):
        return self._step(identity, base_revision, key, by, redo=True)

    def _step(self, identity, base_revision, key, by, *, redo, chosen=None):
        if not isinstance(key, str) or not KEY.match(key):
            raise _invalid('/key', 'an idempotency key of 1-128 letters, digits, ., :, - or _')
        if chosen is not None and (isinstance(chosen, bool) or not isinstance(chosen, int) or chosen < 1):
            raise _invalid('/revision', 'the revision of one of your changes')
        kind = 'redo' if redo else 'undo'
        digest = _digest(dict(base=base_revision, step=kind) if chosen is None else dict(base=base_revision, step=kind, revision=chosen))
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                replay = self._replay(identity, key, digest)
                if replay is not None:
                    self.db.execute('ROLLBACK')
                    return replay
                self.listed(identity)
                revision, document = self._document(identity)
                if base_revision != revision:
                    raise CanvasError('stale_revision', 'The canvas changed since this change was made.', revision=revision)
                # Each author undoes their own changes: a person's undo never takes back what an agent did meanwhile.
                if redo:
                    # An author's undone changes are their newest (their next change ends redo), undone newest first:
                    # the oldest of them is the one undone last.
                    row = self.db.execute("SELECT revision, inverse, after FROM operations WHERE canvas = ? AND kind = 'change' "
                                          'AND undone = 1 AND by IS ? ORDER BY revision LIMIT 1', (identity, by)).fetchone()
                elif chosen is not None:
                    row = self.db.execute("SELECT revision, inverse, after FROM operations WHERE canvas = ? AND kind = 'change' "
                                          'AND undone = 0 AND by IS ? AND revision = ? AND revision > ?',
                                          (identity, by, chosen, revision - UNDO_DEPTH)).fetchone()
                    if row is None:
                        raise CanvasError('nothing_to_undo', 'That change is not one of yours that can still be undone.',
                                          path='/revision', revision=revision)
                else:
                    row = self.db.execute("SELECT revision, inverse, after FROM operations WHERE canvas = ? AND kind = 'change' "
                                          'AND undone = 0 AND by IS ? AND revision > ? ORDER BY revision DESC LIMIT 1',
                                          (identity, by, revision - UNDO_DEPTH)).fetchone()
                if row is None:
                    raise CanvasError('nothing_to_undo', 'There is nothing to redo.' if redo else 'There is nothing to undo.')
                target, inverse, after = row[0], json.loads(row[1]), json.loads(row[2])
                # Put back only what nothing else has changed since; otherwise undo would erase that.
                patches, skipped = _step_back(document, after, inverse) if redo else _step_back(document, inverse, after)
                if not patches:
                    # Everything the step changed is different now: it is spent. It leaves its author's undo and redo,
                    # so the next undo reaches the change before it. Not a stale page: re-reading changes nothing.
                    self.db.execute('UPDATE operations SET undone = 3 WHERE canvas = ? AND revision = ?', (identity, target))
                    self.db.execute('INSERT INTO spent (canvas, key, digest, revision, target) VALUES (?, ?, ?, ?, ?)',
                                    (identity, key, digest, revision, target))
                    self.db.execute('COMMIT')
                    raise CanvasError('undo_blocked', SPENT, revision=revision, dropped=True)
                now = self.clock()
                change = _Change(document, now)

                def work():
                    for patch in patches:
                        change.patch(patch)
                    if any(patch['area'] == 'links' for patch in patches) and not _acyclic(change.document):
                        raise CanvasError('undo_blocked', 'Later links would make a card depend on itself.', reason='cycle',
                                          revision=revision)
                    result = self._commit(identity, revision, change, key, digest, kind, by, [dict(op=kind, revision=target)], now,
                                          target)
                    self.db.execute('UPDATE operations SET undone = ? WHERE canvas = ? AND revision = ?',
                                    (0 if redo else 1, identity, target))
                    self._record(lambda: self.db.execute('COMMIT'), result['patches'])
                    self._note_held(identity, result)
                    return dict(result, skipped=skipped)
                return self._change(identity, change, work)
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute('ROLLBACK')
                raise

    def restore_snapshot(self, identity, base_revision, key, snapshot, *, by=None):
        """Make the canvas look like a snapshot again, as one change that undo can take back. The state it replaces is
        kept as a snapshot first, so the history can bring it back too."""
        if not isinstance(key, str) or not KEY.match(key):
            raise _invalid('/key', 'an idempotency key of 1-128 letters, digits, ., :, - or _')
        old = self.snapshot(identity, snapshot)
        digest = _digest(dict(base=base_revision, restore=snapshot))
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                replay = self._replay(identity, key, digest)
                if replay is not None:
                    self.db.execute('ROLLBACK')
                    return replay
                self.listed(identity)
                revision, document = self._document(identity)
                if base_revision != revision:
                    raise CanvasError('stale_revision', 'The canvas changed since this change was made.', revision=revision)
                now = self.clock()
                change = _Change(document, now)

                def work():
                    if revision:
                        self._auto_snapshot(identity, revision, _dumps(document), now, len(document['cards']))
                    old['cards'] = {name: _no_rewrite(card, document['cards'].get(name)) for name, card in old['cards'].items()}
                    for area in AREAS:
                        for name in sorted(set(change.document[area]) | set(old[area])):
                            if change.document[area].get(name) != old[area].get(name):
                                change.put(area, name, deepcopy(old[area].get(name)))
                    for area in WHOLE:
                        if change.document[area] != old[area]:
                            change.whole(area, deepcopy(old[area]))
                    if not _acyclic(change.document):
                        raise _refused('cycle', None)
                    result = self._commit(identity, revision, change, key, digest, 'change', by,
                                          [dict(op='restore_snapshot', snapshot=snapshot)], now)
                    self._record(lambda: self.db.execute('COMMIT'), result['patches'])
                    self._note_held(identity, result)
                    return result
                return self._change(identity, change, work)
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute('ROLLBACK')
                raise

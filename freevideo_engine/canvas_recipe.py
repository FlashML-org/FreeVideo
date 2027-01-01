"""A work's recipe: the canvas it was made on and the plugins that canvas uses,
written into an exported picture or video so anyone who drags it into FreeVideo can make it the same way.

What a recipe holds (a change here is a privacy change): the cards (kind, place, prompt and settings, links, annotations) and the
plugins' ids, names and versions. Never file paths, the canvas's or a work's name, what was made (versions, results,
uploads), nor anything about the person or the computer: a card's result and a media card's file are left out, a value
that names a file anywhere on the computer is cut to the file's own name, and a card that showed a file loses its title.

Where it is written (both read by the page without uploading the file: app/src/canvas/recipe.ts):
- PNG: an iTXt chunk, keyword `freevideo-recipe`, compressed, just before IEND (readers skip chunks they do not know).
- MP4/MOV: a top-level `uuid` box with our own 16-byte type, after the file's own boxes (players skip it).
The payload is zlib-compressed JSON: {"freevideo_recipe": 1, "made_with": "<FreeVideo version>", "doc": {cards, links,
notes}, "plugins": [{id, name, version}]}.
"""
import json
import re
import struct
import zlib
from pathlib import PurePosixPath, PureWindowsPath

from .canvas_store import RESULTS, is_node

FORMAT = 1
KEYWORD = b'freevideo-recipe'
# Our own box type (a random UUID, fixed): 'uuid' boxes with any other type are not ours.
BOX_UUID = bytes.fromhex('6a1f0b7e2c4d4f3a9e57c1d2f0a8b6e4')
MOST = 1024 * 1024                       # the compressed payload at most; a bigger canvas is not written in
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
IEND = struct.pack('>I', 0) + b'IEND' + struct.pack('>I', zlib.crc32(b'IEND'))

# What a card keeps. Its result (current, versions, ref), legacy and natural size are left out.
CARD_KEPT = ('id', 'type', 'rect', 'z', 'title', 'text', 'settings')
# A card whose title is a file's name (a media card shows the name of the file put in it).
TITLE_IS_A_FILE = ('media',)
# Link fields that name a file (a refine link's mask: an uploaded PNG).
LINK_DROPPED = ('mask',)
# Settings keys that point at something on this computer or in its library, whatever their value.
SETTINGS_DROPPED = {'ref', 'refs', 'path', 'paths', 'file_path', 'folder', 'cover', 'upload', 'uploads', 'input', 'source_file'}
_REF = re.compile(r'^(?:input|output|temp|job|library|work):', re.I)
_ABSOLUTE = re.compile(r'^(?:[A-Za-z]:[\\/]|\\\\|/|~[\\/]|\.\.?[\\/])')
# A path written inside free text (a prompt that names a file on this computer): cut to the file's own name.
_PATH_IN_TEXT = re.compile(r'(?:(?<![\w/])[A-Za-z]:[\\/]|\\\\|(?<![\w.:/])~[\\/]|(?<![\w.:/])/(?=[^\s/]+/))[^\s"\'<>|*?]*')
_PLUGIN_ID = re.compile(r'(?:[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,38}/)?[a-z0-9][a-z0-9-]{0,63}')
MOST_DECODED = 8 * 1024 * 1024           # what a payload may inflate to (a small file must not unpack to gigabytes)


class RecipeError(ValueError):
    pass


def _clean(value, key=None):
    """`value` without what points at this computer: refs and listed keys dropped (None), paths cut to the file's name."""
    if key in SETTINGS_DROPPED:
        return None
    if isinstance(value, dict):
        kept = {}
        for name, item in value.items():
            cleaned = _clean(item, name)
            if cleaned is not None:
                kept[name] = cleaned
        return kept
    if isinstance(value, list):
        return [item for item in (_clean(item) for item in value) if item is not None]
    if isinstance(value, str):
        if _REF.match(value):
            return None
        if _ABSOLUTE.match(value) and not any(c.isspace() for c in value.strip()):
            return _name(value) or None
        return _PATH_IN_TEXT.sub(lambda m: _name(m.group(0)), value)
    return value


def _name(path):
    return PureWindowsPath(path).name if '\\' in path or re.match(r'[A-Za-z]:', path) else PurePosixPath(path).name


def _card(card):
    kept = {name: card[name] for name in CARD_KEPT if name in card}
    if card.get('type') in TITLE_IS_A_FILE:
        kept.pop('title', None)
    if is_node(card) and isinstance(kept.get('settings'), dict):      # what a plugin's node made stands in its settings
        kept['settings'] = {name: value for name, value in kept['settings'].items() if name not in RESULTS}
    if 'settings' in kept:
        kept['settings'] = _clean(kept['settings']) or {}
    if isinstance(kept.get('title'), str):
        kept['title'] = _clean(kept['title'])
    if isinstance(kept.get('text'), str):
        kept['text'] = _clean(kept['text'])
    for name in ('title', 'text'):
        if kept.get(name) is None:
            kept.pop(name, None)
    return kept


def plugin_of(kind):
    """The plugin a card kind belongs to ("<plugin>.<name>", the plugin <owner>/<name> or, before ids had an owner, a
    bare name), else None."""
    if isinstance(kind, str) and '.' in kind:
        head = kind.split('.', 1)[0]
        if _PLUGIN_ID.fullmatch(head):
            return head
    return None


def build(document, installed, made_with):
    """The recipe of a canvas `document` (as stored: cards/links/notes keyed by id). `installed`: the plugins host's
    listing [{id, name, version, ...}], for the names and versions of the plugins the cards use."""
    cards = list(document.get('cards', {}).values()) if isinstance(document.get('cards'), dict) else list(document.get('cards') or [])
    links = list(document.get('links', {}).values()) if isinstance(document.get('links'), dict) else list(document.get('links') or [])
    notes = list(document.get('notes', {}).values()) if isinstance(document.get('notes'), dict) else list(document.get('notes') or [])
    known = {row.get('id'): row for row in installed or [] if isinstance(row, dict)}
    used = []
    for card in cards:
        plugin = plugin_of(card.get('type'))
        if plugin and plugin not in used:
            used.append(plugin)
    plugins = []
    for plugin in used:
        row = known.get(plugin) or {}
        plugins.append({key: value for key, value in dict(id=plugin, name=row.get('name'), version=row.get('version')).items()
                        if isinstance(value, str) and value})
    doc = dict(cards=[_card(card) for card in cards],
               links=[{name: value for name, value in link.items() if name not in LINK_DROPPED} for link in links])
    if notes:
        doc['notes'] = [dict(note, text=_clean(note['text'])) if isinstance(note.get('text'), str) else note for note in notes]
    return dict(freevideo_recipe=FORMAT, made_with=made_with, doc=doc, plugins=plugins)


def encode(recipe):
    payload = zlib.compress(json.dumps(recipe, ensure_ascii=False, separators=(',', ':')).encode('utf-8'), 9)
    if len(payload) > MOST:
        raise RecipeError('the canvas is too large to write into the file')
    return payload


def decode(payload):
    """The recipe in `payload`, or None when it is not one. A recipe of a later format is returned as it is (the page
    says it is from a newer FreeVideo)."""
    try:
        inflater = zlib.decompressobj()
        text = inflater.decompress(payload, MOST_DECODED)
        if inflater.unconsumed_tail:   # more than MOST_DECODED: not read on
            return None
        value = json.loads(text.decode('utf-8'))
    except (zlib.error, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(value, dict) or not isinstance(value.get('freevideo_recipe'), int):
        return None
    return value


def png_chunk(payload):
    # iTXt: keyword, NUL, compression flag 1, method 0, language tag (empty), NUL, translated keyword (empty), NUL, text.
    # The text is the zlib stream itself (iTXt's own compression is zlib), so `payload` goes in as it is.
    data = KEYWORD + b'\x00\x01\x00\x00\x00' + payload
    return struct.pack('>I', len(data)) + b'iTXt' + data + struct.pack('>I', zlib.crc32(b'iTXt' + data))


def mp4_box(payload):
    return struct.pack('>I', 8 + 16 + len(payload)) + b'uuid' + BOX_UUID + payload


def placement(head, tail, size, suffix):
    """Where a recipe goes in a file of `size` bytes whose first and last bytes are `head` and `tail` (at least 12
    each): (kind, at) — the file's bytes before `at`, then the recipe, then the rest — or None for a file it is not
    written into."""
    suffix = suffix.lower()
    if suffix == '.png' and head.startswith(PNG_SIGNATURE) and tail.endswith(IEND):
        return 'png', size - len(IEND)
    if suffix in ('.mp4', '.mov', '.m4v') and head[4:8] == b'ftyp':
        return 'mp4', size
    return None


def wrap(kind, payload):
    return png_chunk(payload) if kind == 'png' else mp4_box(payload)


def read(data):
    """The recipe written in a file's bytes `data`, else None (tests; the page reads its own copy)."""
    if data.startswith(PNG_SIGNATURE):
        at = len(PNG_SIGNATURE)
        while at + 12 <= len(data):
            length = struct.unpack('>I', data[at:at + 4])[0]
            kind = data[at + 4:at + 8]
            body = data[at + 8:at + 8 + length]
            if kind == b'iTXt' and body.startswith(KEYWORD + b'\x00\x01\x00\x00\x00'):
                return decode(body[len(KEYWORD) + 5:])
            if kind == b'IEND':
                return None
            at += 12 + length
        return None
    at = 0
    while at + 8 <= len(data):
        size, kind = struct.unpack('>I', data[at:at + 4])[0], data[at + 4:at + 8]
        head = 8
        if size == 1:
            size, head = struct.unpack('>Q', data[at + 8:at + 16])[0], 16
        elif size == 0:
            size = len(data) - at
        if size < head:
            return None
        if kind == b'uuid' and data[at + head:at + head + 16] == BOX_UUID:
            return decode(data[at + head + 16:at + size])
        at += size
    return None

"""A card's size on the canvas, as the page draws it: the server's automatic layouts place cards at these sizes.

The page sizes a card by what it is (app/src/core/cardBox.ts cardSize): what a card makes (a shot, a
picture) covers what 320 x 180 covers in its own frame, with neither side over 400: 16:9 320 x 180, 9:16 180 x 320,
1:1 240 x 240, 4:3 277 x 208, 21:9 367 x 157. What goes into one stands in the inputs' column, 168 wide: a character
168 x 210, a script 168 x 150; a scene covers what 320 x 180 covers and a prop what 210 x 210 does, in the shape of its
picture (canvas_cast). An imported file is as large as any card of its own frame (320 x 180 while its frame is not
known). A text card is 240 wide and as high as its words make it within 76 to 360, an enhanced prompt 320 with 3 to 13 lines, a skill as a text card
with its name over the words:
the lines are counted by the rule below, never measured. A sound (an empty audio card, or a file named as one) is 320 x 128. A card that makes something takes its frame from its own aspect
('w:h'), else its size to make (settings.width/height), else the size of the file it shows (card.natural, read only:
a dropped picture's pixels); with none of these it is 320 x 180. An imported file's frame is its natural size only:
settings.width/height are what a generation asks for and never describe a file.

A card's stored rect.w and rect.h are not what the page draws (an imported or older canvas stores 280 x 220): every
placement reads card_box, never the stored width and height. tests/test_canvas_box.py checks these numbers and the rule
against the page's own file.
"""
import math
import re

CARD_SIZE = dict(w=320, h=180)   # a card that makes something, its frame unknown (cardBox.ts CARD_SIZE)
AREA, LONGEST = CARD_SIZE['w'] * CARD_SIZE['h'], 400   # what such a card covers; the longest either side gets
INPUT_W = 168
INPUTS = dict(cast=dict(w=INPUT_W, h=210), script=dict(w=INPUT_W, h=150), lora=dict(w=280, h=132), join=dict(w=320, h=384), agent=dict(w=240, h=96))
SCRIPT = dict(w=320, h=220, least=dict(w=240, h=132), most=dict(w=720, h=800))   # a script card, as large as a corner of it was dragged to (cardBox.ts SCRIPT)
PLACES = dict(setting=CARD_SIZE, prop=dict(w=210, h=210))   # a scene and a prop without a picture, and what each covers with one
SOUND_SIZE = dict(w=320, h=128)   # a sound: an empty audio card, or an imported sound file (cardBox.ts SOUND_SIZE)
TEXT = dict(least=76, most=360, pad=16, line=22, wide=14, narrow=7.5)   # words in a card: 14/22 inside 16 all round
FIT = dict(w=320, least=180, most=900)          # a plugin's own card, as tall as what it shows (card.fit; cardBox.ts FIT)
WORDS = dict(text=240, enhance=320, skill=240)   # the cards that are words, and how wide each is
ENHANCE = dict(more=60, least=3, most=13)   # a prompt enhance card: its name over 3 to 13 lines (cardBox.ts ENHANCE)
SKILL = dict(head=28, least=120, empty=142)   # a skill: its name over its words, or over its keys while empty (cardBox.ts SKILL)
SHARED = dict(head=28, foot=36)   # over a text card's words while they are shared, its name; under them, what is shared into it (cardBox.ts HEAD, FOOT)
SOUND_FILE = re.compile(r'\.(wav|flac|m4a|mp3|ogg|aac|opus)$', re.I)
_FRAME = re.compile(r'(\d+(?:\.\d+)?):(\d+(?:\.\d+)?)')
DEFAULT_FRAME = dict(image='16:9', shot='16:9')   # the frame a card made here has until one is chosen (cardBox.ts DEFAULT_FRAME)


def _round(value):
    """JavaScript's Math.round: halves go up (Python's round takes halves to the even number)."""
    return math.floor(value + .5)


def _number(value):
    return type(value) in (int, float) and value > 0


def over(size):
    """width / height of {width, height} when both are numbers above 0, else None."""
    size = size if isinstance(size, dict) else {}
    width, height = size.get('width'), size.get('height')
    return width / height if _number(width) and _number(height) else None


def emptied(card):
    """Shows no file (any more, a file put on it was taken back): the frame it had from one is not its own (cardBox.ts emptied)."""
    return not card.get('ref') and card.get('versions') == []


def ratio(card):
    """The width over the height of a card that makes something: its own aspect ('w:h'), else its size to make, else
    its file's natural size; None when it has none of these."""
    # A shot whose first frame was changed after its video was made keeps that video's shape (canvas_store._followed).
    drawn = card['settings'].get('aspect_drawn') if isinstance(card.get('settings'), dict) else None
    if isinstance(drawn, dict) and over(drawn.get(card.get('current'))):
        return over(drawn[card['current']])
    # A picture the person edited (a version of their own, input:) is drawn in its own shape, whatever frame it was made in.
    versions = card.get('versions') if isinstance(card.get('versions'), list) else []
    shown = next((v for v in versions if isinstance(v, dict) and v.get('id') == card.get('current')), None)
    if shown and str(shown.get('ref') or '').startswith('input:'):
        edited = over(card.get('natural'))
        if edited is not None:
            return edited
    settings = card.get('settings') if isinstance(card.get('settings'), dict) else {}
    found = _FRAME.fullmatch(settings['aspect']) if isinstance(settings.get('aspect'), str) else None
    if found and float(found[1]) > 0 and float(found[2]) > 0:
        return float(found[1]) / float(found[2])
    found = over(settings)
    found = found if found is not None or emptied(card) else over(card.get('natural'))
    if found is not None:
        return found
    # Only a card made here (one with a box: settings, or nothing made yet); a file brought in keeps its unknown frame.
    made = card.get('settings') is not None or not card.get('current')
    frame = DEFAULT_FRAME.get(card.get('type')) if made else None
    if not frame:
        return None
    w, h = (float(n) for n in frame.split(':'))
    return w / h


def lines(text, w):
    """The lines the words take in a card w wide: a character from U+2E80 up (CJK, kana, hangul, full-width) is 14 wide, any
    other 7.5; a line break ends a line (cardBox.ts lines)."""
    inner = w - 2 * TEXT['pad']
    total = 0
    for line in text.split('\n'):
        width = sum(TEXT['wide'] if ord(ch) >= 0x2e80 else TEXT['narrow'] for ch in line)
        total += max(1, math.ceil(width / inner))
    return total


def starred(card):
    """Whether a text card keeps its person's words and the assistant's, whichever is in force: one row more, for the star
    or the two keys that go from one to the other (cardBox.ts starred, core/promptSides.ts promptBy)."""
    settings = card.get('settings')
    by = settings.get('prompt_by') if isinstance(settings, dict) else None
    if card.get('type') != 'text' or not isinstance(by, dict):
        return False
    own, given = by.get('own'), by.get('ai')
    return isinstance(own, str) and bool(own.strip()) and isinstance(given, str) and own != given and (card.get('text') or '') in (own, given)


def is_sound(card):
    """An empty audio card, or an imported file whose name says it is a sound (cardBox.ts isSound)."""
    if card.get('type') != 'media':
        return False
    settings = card.get('settings')
    if isinstance(settings, dict) and settings.get('empty') == 'audio':
        return True
    ref = card.get('ref')
    for version in card.get('versions') or []:
        if isinstance(version, dict) and version.get('id') == card.get('current'):
            ref = version['ref'] if version.get('ref') is not None else ref
            break
    return isinstance(ref, str) and bool(SOUND_FILE.search(ref))



def fit_height(card):
    """The height a plugin's own card ("<plugin>.<name>") is drawn at, as the page that draws it measured it (card.fit,
    canvas_store); None for any other card, or one not measured yet (cardBox.ts fitHeight)."""
    kind = str(card.get('type') or '')
    fit = card.get('fit')
    if '.' not in kind or '.node-' in kind or not isinstance(fit, dict):
        return None
    h = fit.get('h')
    if isinstance(h, bool) or not isinstance(h, (int, float)) or not -1e20 < h < 1e20:
        return None
    return int(min(FIT['most'], max(FIT['least'], round(h))))


def script_size(settings):
    """What a script card is drawn at (cardBox.ts scriptSize): one an earlier version broke into shots keeps the room it had beside them."""
    script = settings.get('script') if isinstance(settings.get('script'), dict) else {}
    size = script.get('size')
    sides = [size.get(side) for side in ('w', 'h')] if isinstance(size, dict) else []
    if not sides or any(isinstance(side, bool) or not isinstance(side, (int, float)) or not -1e20 < side < 1e20 for side in sides):
        return dict(INPUTS['script']) if script.get('segment') else dict(w=SCRIPT['w'], h=SCRIPT['h'])
    return {side: int(min(SCRIPT['most'][side], max(SCRIPT['least'][side], math.floor(size[side] + .5)))) for side in ('w', 'h')}


def card_size(card):
    """{w, h} the page draws `card` at (a card dict with 'type', 'settings', 'natural', 'text', 'ref', 'current' and
    'versions'; any may be missing)."""
    card = card if isinstance(card, dict) else {}
    kind = card.get('type')
    if kind in WORDS:
        text = card.get('text') if isinstance(card.get('text'), str) else ''
        if kind == 'enhance':
            rows = min(ENHANCE['most'], max(ENHANCE['least'], lines(text, WORDS['enhance'])))
            return dict(w=WORDS['enhance'], h=ENHANCE['more'] + TEXT['line'] * rows)
        if kind == 'skill':
            least = SKILL['least'] if text.strip() else SKILL['empty']
            return dict(w=WORDS['skill'], h=SKILL['head'] + min(TEXT['most'], max(least, 2 * TEXT['pad'] + TEXT['line'] * lines(text, WORDS['skill']))))
        # A text card standing in a column of frames is as wide as an enhanced prompt (settings.wide), as cardBox.ts does.
        settings = card.get('settings')
        width = WORDS['enhance'] if kind == 'text' and isinstance(settings, dict) and settings.get('wide') is True else WORDS[kind]
        return dict(w=width, h=min(TEXT['most'], max(TEXT['least'], 2 * TEXT['pad'] + TEXT['line'] * (lines(text, width) + starred(card)))))
    if is_sound(card):
        return dict(SOUND_SIZE)
    # A scene or a prop is drawn in its picture's own shape (natural); one placed before cards kept that is a character's size.
    settings = card.get('settings') if isinstance(card.get('settings'), dict) else {}
    if kind == 'script':
        return script_size(settings)
    own = PLACES.get(settings.get('cast_kind')) if kind == 'cast' else None
    if kind in INPUTS and not own:
        return dict(INPUTS[kind])
    fit = fit_height(card)
    if fit is not None:
        return dict(w=FIT['w'], h=fit)
    # An imported file: its own size (natural) alone says its frame, and it is as large as any card of that frame; without
    # it, as a card with no frame (cardBox.ts cardSize).
    found = (None if emptied(card) else over(card.get('natural'))) if own or kind == 'media' else ratio(card)
    if not found:
        return dict(own or CARD_SIZE)
    area = own['w'] * own['h'] if own else AREA
    w, h = math.sqrt(area * found), math.sqrt(area / found)
    k = min(1, LONGEST / max(w, h))
    return dict(w=_round(w * k), h=_round(h * k))


def card_box(card):
    """{x, y, w, h}: the card's stored place and the size it is drawn at."""
    rect = card.get('rect') or {}
    return dict(x=rect.get('x', 0), y=rect.get('y', 0), **card_size(card))

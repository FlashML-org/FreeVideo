"""Script cards and episodes on the canvas: a pasted script broken into a shot table, and the next episode.

A script card (type 'script') keeps the whole script in its text. Breaking it down makes one shot card per row
of the shot table and puts them, in order, into one segment the script card names (settings.script.segment). A row
is not a copy of a card: the table and the card read and write the same fields of the same card.

    picture     settings.prompt
    seconds     settings.seconds
    size        settings.shot.framing
    lines       settings.shot.lines  [{who, line, how?}]
    camera      settings.shot.camera
    sound       settings.shot.sound
    cast        cast cards linked into the shot as references; names the cast library did not know stay in
                settings.shot.names until a card is made for them;
                settings.shot.heard: those who are only heard in it, whose cards are linked for the voice alone;
                settings.shot.place: {said, plain}: what its description begins with of its place, and that without the looks

A script that already is a shot table (a Markdown or tab-separated table whose header names the columns) is read
as it is, without a model. Any other script is read into beats (scene headings, action paragraphs, lines with their
speakers, word for word), cut into parts the local model answers in one go, and the model only groups each part's
numbered beats into shots, picks a size from five and writes a one-sentence description: the lines in the table are
the script's own words. The question goes through the built-in director's ask (the same local model and job queue as
an Autopilot film) and its schema check, three tries a part. Nothing here reads files or the network; the routes hand
in the canvas document, the cast rows and `ask`.

An episode is one canvas (canvases.project, canvases.episode). The next episode keeps the cast, settings and prop
cards and the script's style, size and quality; its script is empty and it has no shots.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import logging
import math
import re
import secrets
import unicodedata

from . import canvas_script_layout as layout
from . import canvas_script_prompt as prompts
from .canvas_script_prompt import (NOT_SPEAKERS, PICTURE_LABELS, SAID_LABELS, SEEN_FIELDS, SHOT_FIELDS, SPEAKING, SPEAKING_HOW, SPEAKING_TO,
                                    SPEAKING_TO_AFTER, SPEAKING_TO_HOW, SPEAKING_TWO, SPEAKING_VOICE)
from . import canvas_cast
from .canvas_box import CARD_SIZE, card_box, card_size

log = logging.getLogger(__name__)
from .chain_plan import MAX_SECONDS
from .geometry import SHORTEST_SECONDS
from .i18n import fill
from .video_request import new_card


# Where new cards go: shot cards in rows to the right of the script card, cast cards in one row above them, each card
# at the size the page draws it (canvas_box) and GAP apart.
GAP = 40
COLUMNS = 6
MARGIN = 80

# The canvas store's own id and key rules (canvas_store.ID, canvas_store.KEY).
ID = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
KEY = re.compile(r'^[A-Za-z0-9_.:-]{1,128}$')

# A breakdown keeps all of the script: every row, every word and the length it gives. Only a length under the current
# shortest is raised to it, where the table shows it; one too long for this computer is said so when it runs.
DEFAULT_SECONDS = 5
PART_CHARS = 800        # script characters in one question: its shots fit the reply's 1500 tokens (measured)

# Header words of a pasted shot table, by column. Compared after casefold, without spaces or punctuation.
COLUMN_WORDS = {
    'number': ('镜号', '镜头号', '序号', '编号', 'shot', 'shotno', 'no', 'number', '#'),
    'framing': ('景别', '景', '镜头景别', 'framing', 'shotsize', 'size'),
    'action': ('画面', '画面内容', '画面描述', '内容', '描述', '镜头内容', 'action', 'visual', 'picture', 'description'),
    'lines': ('台词', '对白', '台词对白', '对话', 'dialogue', 'lines', 'line'),
    'seconds': ('时长', '时长秒', '秒', '秒数', 'duration', 'seconds', 'time', 'length'),
    'cast': ('出场角色', '出场人物', '角色', '人物', 'cast', 'characters', 'character'),
    'camera': ('运镜', '镜头运动', '机位', 'camera', 'movement'),
    'sound': ('音效', '声音', '音乐', 'sound', 'sfx'),
}

# The start of a scene: 第3场 / 场景二 / 3、内 / 3. 日 外 / INT. / EXT. / 【...】 / a Markdown heading.
SCENE = re.compile(
    r'^\s*(?:第\s*[0-9一二三四五六七八九十百零〇两]+\s*[场場幕集]|[场場]景?\s*[0-9一二三四五六七八九十百零〇两]+'
    r'|[0-9]+\s*[、.．]\s*(?:内|外|日|夜|晨|昏)'
    # 1-1 日 内 客厅, 1-2 客厅 夜/内: the numbers of an episode and its scene, with when or on which side it is. Counted,
    # as two runs of any length next to each other took minutes on a long line of spaces.
    r'|[0-9]{1,4}\s{0,4}[-－–—]\s{0,4}[0-9]{1,4}\s{0,4}[、.．]?\s{0,4}(?=(?:[^\n]{0,30}[\s/／、,，.．])?[日夜晨昏晚内內外]{1,2}(?:[\s/／、,，]|$))|(?:INT|EXT|INT\./EXT)\.|【[^】]{1,40}】|#{1,6}\s)', re.I | re.M)
SENTENCE = re.compile(r'(?<=[。！？!?；;…])|(?<=\.)(?=\s)')
SPEAKER = re.compile(r'^\s*([^：:（(]{1,24}?)\s*(?:[（(]([^）)]{1,40})[）)])?\s*[：:]\s*(.+?)\s*$')
# A space stands between two names written in Chinese, and inside one written in Latin or Cyrillic letters ("Uncle Zhao").
_SPACED = r"A-Za-z0-9\u00c0-\u024f\u0400-\u04ff.'’"
NAME_SPLIT = re.compile(r'[、,，/;；|\r\n\t]+|(?<![%s])\s+|\s+(?![%s])' % (_SPACED, _SPACED))


def _plain(text):
    """A header word or a name as compared: casefold, no spaces, punctuation or symbols."""
    text = unicodedata.normalize('NFKC', text or '').casefold()
    return ''.join(c for c in text if c == '#' or not unicodedata.category(c)[0] in 'PZSC')


# The traditional letters of the header words above and of the shot sizes.
SIMPLE = str.maketrans('號鏡頭編別畫內詞臺對話時長數場運動機聲樂點裝節稱遠寫', '号镜头编别画内词台对话时长数场运动机声乐点装节称远写')


def _head(text):
    """A header word as compared, whichever way it is written."""
    return _plain(text).translate(SIMPLE)


def _text(value):
    return re.sub(r'<br\s*/?>', '\n', str(value or ''), flags=re.I).strip()


def digest(text):
    return hashlib.sha256((text or '').encode()).hexdigest()[:16]


# Seconds and lines ------------------------------------------------------------------------------------------
def seconds_of(value):
    """'3', '3s', '3 秒', '3.5', '00:04', '1分10秒' -> seconds, no shorter than the current shortest; anything else -> None."""
    text = unicodedata.normalize('NFKC', str(value or '')).strip().lower()
    if not text:
        return None
    match = re.fullmatch(r'(\d+):(\d{1,2}(?:\.\d+)?)', text)
    if match:
        number = int(match[1]) * 60 + float(match[2])
    else:
        match = re.fullmatch(r'(?:(\d+(?:\.\d+)?)\s*(?:分钟?|min|m)\s*)?(?:(\d+(?:\.\d+)?)\s*(?:秒钟?|s|sec|secs|seconds?)?)?', text)
        if not match or not (match[1] or match[2]):
            return None
        number = float(match[1] or 0) * 60 + float(match[2] or 0)
    if number <= 0:
        return None
    number = max(SHORTEST_SECONDS, round(number, 3))
    return int(number) if number == int(number) else number


def _name(text):
    """A person's name as it is typed: "@Lin", as a text card or a prompt names a character, is Lin."""
    name = text.strip()
    return name.lstrip('@＠').strip() or name


def lines_of(value):
    """A dialogue cell -> [{who, line, how?}]. 'Lin: Hello' and '林（轻声）：来了。' name who speaks; a line
    without a name keeps who empty (a voice over, or one the table did not attribute)."""
    rows = []
    for part in re.split(r'\n|(?<=[」”"])\s*[/／]\s*|\s+/\s+', _text(value)):
        part = part.strip().strip('“”"「」')
        if not part or part in ('-', '—', '无', '無', '/', 'none', 'n/a'):
            continue
        match = SPEAKER.match(part)
        if match and not re.search(r'[。！？!?]', match[1]):
            line = match[3].strip().strip('“”"「」')
            if line:
                row = dict(who=_name(match[1]), line=line)
                if match[2]:
                    row['how'] = match[2].strip()
                rows.append(row)
                continue
        rows.append(dict(who='', line=part))
    return rows


def names_of(value):
    seen = []
    for name in NAME_SPLIT.split(re.sub(r'[^\S\r\n\t]+', ' ', _text(value))):
        name = _name(name)
        if name and name not in ('-', '—', '无', '無', '/') and name not in seen:
            seen.append(name)
    return seen


# A pasted shot table ----------------------------------------------------------------------------------------
def _cells(line):
    line = line.strip()
    if '\t' in line:
        return [c.strip() for c in line.split('\t')]
    if line.startswith('|') or line.count('|') >= 2:
        return [c.strip() for c in line.strip('|').split('|')]
    return None


def _columns(header):
    found = {}
    for index, cell in enumerate(header):
        word = _head(cell)
        for column, words in COLUMN_WORDS.items():
            if column not in found and word in {_plain(w) for w in words}:
                found[column] = index
                break
    return found


# A picture column whose word any list of the script may have, the number words only a shot table has, and the columns that
# say what another list is of.
ANY_LIST = {'内容', '描述', 'description'}
SHOT_NUMBERS = {'镜号', '镜头号', 'shot', 'shotno'}
OTHER_LISTS = {'道具', '人物', '角色', '出场人物', '出场角色', '服装', '场景', '地点', '场次', '场', '章节', '集', '音效', '声音', '音乐', '名称', '姓名',
               'prop', 'props', 'character', 'characters', 'cast', 'costume', 'location', 'scene', 'act', 'episode', 'sound', 'sfx', 'music', 'name', 'item'}


def _of_shots(header, columns):
    """A table is read as shots unless its header says it is of something else: a shot lost is worse than a row too many."""
    if _head(header[columns['action']]) not in ANY_LIST or set(columns) & {'framing', 'lines', 'camera'}:
        return True
    if 'number' in columns and _head(header[columns['number']]) in SHOT_NUMBERS:
        return True
    return not OTHER_LISTS & set(map(_head, header))


def _goes_on(first, other):
    """Whether the table `other`, a (header, columns) as `first` is, has more of the shots of `first`: the same header, or a
    shot table's in the same writing (the script's translation beside it is not more of it)."""
    one, two = [sorted(filter(None, map(_head, header))) for header, _ in (first, other)]
    chinese = lambda words: any('\u4e00' <= letter <= '\u9fff' for letter in ''.join(words))
    return one == two or _of_shots(*first) and _of_shots(*other) and chinese(one) == chinese(two)


def parse_table(text):
    """The rows of a shot table pasted as the script, or None when the script is not one.

    A table is a header row with a picture column and at least one of number, size, lines or seconds, then rows of
    the same shape. Markdown separator rows (|---|) are skipped; text before, between and after tables is ignored, and
    the rows of several tables (one a scene) follow each other. Another list in the script (its props, its people) is not
    one of them."""
    tables, rows, header, columns, read = [], [], None, {}, False
    for line in (text or '').splitlines():
        cells = _cells(line)
        if cells is None:
            if line.strip() and read:       # a note between the header and the first row is part of the table
                header = None       # past this table; the script may hold another (one a scene)
            continue
        found = _columns(cells)
        if 'action' in found and set(found) & {'number', 'framing', 'lines', 'seconds'}:
            header, columns, read, rows = cells, found, False, []
            tables.append(((header, columns), rows))
            continue
        if header is None or all(re.fullmatch(r':?-{2,}:?', c) or not c for c in cells):
            continue
        read = True
        cells += [''] * (len(header) - len(cells))
        get = lambda column: cells[columns[column]] if column in columns else ''
        action = _text(get('action'))
        lines_ = lines_of(get('lines'))
        if not action and not lines_:
            continue
        rows.append(dict(framing=framing(get('framing')), action=action, lines=lines_,
                         seconds=seconds_of(get('seconds')), cast=names_of(get('cast')),
                         camera=_text(get('camera')), sound=_text(get('sound'))))
    tables = [table for table in tables if table[1]]
    if not tables:
        return None
    first = next((head for head, _ in tables if _of_shots(*head)), tables[0][0])
    return [row for head, rows in tables if _goes_on(first, head) for row in rows]


# Cutting a script into parts --------------------------------------------------------------------------------
def _pieces(text, limit, pattern):
    out, current = [], ''
    for piece in pattern.split(text):
        if not piece:
            continue
        if current and len(current) + len(piece) > limit:
            out.append(current)
            current = ''
        current += piece
    if current:
        out.append(current)
    return out


# Beats: the script as numbered lines ----------------------------------------------------------------------------
# A script line that is someone speaking: 许晴：……, 许晴（轻声）：……, 老周：（头也不抬）……, Lin: ...
# or a name of several words in capitals, as an English script has it (DR. LEE: ...).
LINE = re.compile(r'^\s*([^\s：:（()）,，。！？!?、;；"“”「」]{1,12}|[A-Z][A-Z0-9.\'’-]*(?: [A-Z0-9][A-Z0-9.\'’-]*){1,3})\s*(?:[（(]([^）)]{1,40})[）)])?\s*[：:]\s*'
                  r'(?:[（(]([^）)]{1,40})[）)])?\s*(.+?)\s*$')
# A line of its own that says how the script goes on, or heads a list: nothing to see in it.
CUES = re.compile(r'(?:全?剧终|全?文?完|本[集场]完|(?:未完)?待续|淡入|淡出|切至|切到|切回|转场|闪回(?:结束)?|人物表|人物小传|人物介绍|出场人物'
                  r'|fade (?:in|out)|(?:smash |match |jump )?cut to|dissolve to|(?:the )?end|characters)', re.I)
TITLE_CHARS = 20        # a first line up to this long, without a stop and right before a scene heading, is the title
# Speakers who are not someone on screen: their lines are kept, but they are not cast.
VOICES = {_w.casefold() for _w in ('画外音', '旁白', '内心独白', '独白', '广播', '电话', 'os', 'vo', 'v.o.', 'o.s.', 'narrator',
                                   'voice over', 'voice-over')}
INTRO = re.compile(r'([^\s，。！？、（(]{1,12})[（(]([^）)]{6,200})[）)]')
ACTION_CHARS = 160      # an action paragraph longer than this is cut into beats at sentences


def _label(name):
    """The field of the script a word before a colon labels, '' when it is somebody: 画面, 剧本1, 场景A. 角色A and 人物1 are somebody."""
    name = _name(name).casefold()
    if name not in NOT_SPEAKERS:
        name = re.sub(r'\s?(?:%s|[a-z])$' % layout.NUMBER, '', name)
        if name in prompts.PEOPLE_LABELS:
            return ''
    return name if name in NOT_SPEAKERS else ''


def parse_beats(text):
    """The script as beats in order: {'kind': 'scene'|'action'|'line'|'note', 'text', 'who'?, 'how'?}. A scene heading (or
    the title) is context for the shots after it; an action paragraph is one beat, cut at sentences when long; a
    line of dialogue keeps the speaker's name and its words exactly as written. The heading of a shot (镜1（约12秒）场景A) is a
    scene beat with 'shot', and with the 'seconds' and the place ('where') it gives; the lists before the drama (people, places)
    are notes: nobody says them and nothing of them is a shot."""
    beats = _beats(text, lists=True)
    return beats if any(b['kind'] in ('action', 'line') and not _only_a_note(b) for b in beats) else _beats(text, lists=False)


def _beats(text, lists):
    beats, places = [], {}
    people, shot, ended = set(), None, 0
    listing, gap, begun = None, False, False        # the list the lines are of, an empty line in it, and whether the drama has begun
    waiting = list(reversed((text or '').replace('\r\n', '\n').split('\n')))

    def note(of, line, **more):
        beats.append(dict(kind='note', of=of, text=line, **more))

    while waiting:
        line = waiting.pop().strip()
        if not line:
            gap = listing is not None and listing[1] > 0
            continue
        of = layout.list_heading(line) if lists and not begun else None
        if of:
            listing, gap = [of, 0], False
            note(of, line)
            continue
        line = layout.bracketed_action(line) or line
        bare = line.lstrip('*_ ')           # a heading may be set in bold: **第一场 清晨 海边**
        heads = layout.shot_heading(line, places, ended)
        scene = heads is None and (SCENE.match(bare) or line.startswith(('《', '<<')))
        loose = None if heads is not None or scene else layout.loose_heading(line)
        if heads is not None or scene or loose:
            listing = None
        if listing and (gap and not (listing[0] == 'people' and layout.is_person(line)) or layout.drama_begins(line, people, listing[0])):
            listing = None
        if listing or lists and not begun and heads is None and not scene and not loose and layout.is_person(line):
            kind = listing[0] if listing else 'people'
            person = layout.person(line) if kind == 'people' else None
            if not (person and person[0] in people or kind == 'places' and person and person[0] in people):
                if person:
                    people.add(person[0])
                    note(kind, line, who=person[0], look=person[1])
                else:
                    _put_place(places, line) if kind == 'places' else None
                    note(kind, line)
                if listing:
                    listing[1], gap = listing[1] + 1, False
                continue
            listing = None                  # named a second time: somebody speaks
        if heads is not None:
            begun = True
            ended = heads.get('ends') or ended + heads.get('seconds', 0)
            shot = dict(kind='scene', shot=True, text=line, **{key: heads[key] for key in ('seconds', 'framing') if key in heads})
            if 'where' in heads:
                shot.update(where=heads['where'][:2] + heads['where'][3:], text='%s %s' % (line, heads['where'][2]))
            inner = layout.loose_heading(heads['rest']) if heads['rest'] else None
            if inner:
                shot['where'] = scene_place(inner)
            elif heads['rest']:
                waiting.append(heads['rest'])
            beats.append(shot)
            continue
        if scene or loose:
            begun = begun or not re.match(r'[《<#]|第\s*\S{1,4}\s*集', bare)
            shot = None
            beats.append(dict(kind='scene', text=line, **(dict(where=scene_place(loose), loose=True) if loose else {})))
            continue
        line = re.sub(r'^[△▲]\s*(?=\S)', '', line)
        match = LINE.match(line)
        label = _label(match[1]) if match else ''
        size = layout.shown(_name(match[1])) if match and not label else None
        said = re.split('[：:]', line, maxsplit=1)[1].strip() if label or size is not None else ''
        if size is not None:
            # What is beside the size in brackets is of the picture too: 特写（手机屏幕）：……
            line, label = '，'.join(filter(None, (match[2], said))), '画面'
        elif label in PICTURE_LABELS and said:
            line = said
        elif label in SAID_LABELS:
            if said not in ('无', '無', '-', '—', '/', 'none'):
                inner = LINE.match(said)
                if inner and not _label(inner[1]):
                    waiting.append(said)
                else:
                    beats.append(dict(kind='line', who=None, text=said.strip('“”"「」')))
            continue
        elif label == '场景' and lists:
            where = places.get(said.upper())
            if where and shot:
                shot.update(where=where[:2] + where[3:])
            elif not where:
                _put_place(places, line)
        elif label in SHOT_FIELDS and shot:
            value = seconds_of(said.lstrip('约大')) if SHOT_FIELDS[label] == 'seconds' else said
            if value and SHOT_FIELDS[label] not in shot:
                shot[SHOT_FIELDS[label]] = value
                ended += value if SHOT_FIELDS[label] == 'seconds' else 0
        if match and not label and not CUES.fullmatch(_name(match[1])) and match[4].strip():
            begun = True
            beat = dict(kind='line', who=_name(match[1]), text=match[4].strip().strip('“”"「」'))
            how = match[2] or match[3]
            if how:
                beat['how'] = how.strip()
            beats.append(beat)
            continue
        for piece in (_pieces(line, ACTION_CHARS, SENTENCE) if len(line) > ACTION_CHARS else [line]):
            if piece.strip():
                beats.append(dict(kind='action', text=piece.strip(), **({'framing': size} if size else {})))
                begun = begun or bool(beats[0] is not beats[-1] and not _only_a_note(beats[-1]))
    _settle(beats, people)
    first = beats[0] if len(beats) > 1 and beats[1]['kind'] in ('scene', 'note') else None
    if first and first['kind'] == 'action' and len(first['text']) <= TITLE_CHARS and first['text'][-1] not in STOPS:
        first['title'] = True
    return beats


def _put_place(places, line):
    """Keep a line of the places' list by its label and by its name, as a shot's heading names it."""
    found = layout.place(line)
    if found:
        label, name, time = found
        places[name] = (time, name, line, layout.place_looks(line))
        if label:
            places[label] = places[name]


def _settle(beats, people):
    """What only the whole script tells: who 苏大山画外喊 is, who says a line under 台词： without a name, and whether a loose scene
    heading has anything to shoot after it (without, it is a picture itself: 外景 城市夜景)."""
    known = people | {b['who'] for b in beats if b['kind'] == 'line' and b['who']}
    for index, beat in enumerate(beats):
        if beat['kind'] == 'line' and beat['who'] is None:
            before = next((b['text'] for b in reversed(beats[:index]) if b['kind'] in ('action', 'scene')), '')
            named = [name for name in known if _named(name, before)]
            beat['who'] = named[0] if len(named) == 1 else '旁白'
        elif beat['kind'] == 'line':
            # Somebody who says only this one line is known by what they do: 苏晴坐下。苏晴低声说：……
            seen = {beat['who'][:n] for n in range(2, 5) if any(b['kind'] == 'action' and beat['who'][:n] in b['text'] for b in beats)}
            found = layout.spoken_by(beat['who'], known | seen)
            if found:
                beat['who'] = found[0]
                if found[1]:
                    beat.setdefault('how', found[1])
        elif beat.pop('loose', None):
            after = next((b for b in beats[index + 1:] if not _only_a_note(b)), None)
            if after is None or after['kind'] == 'scene' and not after.get('shot'):
                beat.pop('where')
                beat['kind'] = 'action'


def speakers(beats):
    return list(dict.fromkeys(b['who'] for b in beats if b['kind'] == 'line'))


def listed(beats):
    """The people of the script's own list, who may never say a word."""
    return list(dict.fromkeys(b['who'] for b in beats if b['kind'] == 'note' and b.get('who')))


def is_voice(name):
    return (name or '').strip().casefold() in VOICES or layout.only_a_voice(name)


def _heard_only(line):
    """Whether nobody is seen saying a line: a voice, or somebody out of the picture."""
    return is_voice(line['who']) or layout.off_screen(line.get('how')) and not _thought(line)


def _thought(line):
    """Whether somebody only thinks the line, or says it over their own picture ('seen', rows_from_shots): they are seen, and do not speak."""
    return bool(line.get('seen')) or not is_voice(line['who']) and layout.thought(line.get('how'), line.get('line') or line.get('text') or '')


def _silent(lines, seen):
    """Who is in the picture (`seen`: what the script shows in it) with the lips closed while their own voice is heard, a thought or
    a voice-over. Not somebody who also says a line there."""
    aloud = {l['who'] for l in lines if not _heard_only(l) and not _thought(l)}
    return [who for who in dict.fromkeys(l['who'] for l in lines if _thought(l) or layout.voice_over(l.get('how')) and _named(l['who'], seen))
            if who not in aloud]


def looks(beats, names):
    """What the script says a person looks like where they first appear: 许晴（二十六岁，短发……） -> that text."""
    found = {b['who']: b['look'] for b in beats if b['kind'] == 'note' and b.get('look')}
    for beat in beats:
        if beat['kind'] != 'action':
            continue
        for match in INTRO.finditer(beat['text']):
            name = match[1]
            for known in names:
                if name.endswith(known) and known not in found:
                    found[known] = match[2].strip()
    return found


def split_beats(beats, limit=None):
    """Beats in parts of about `limit` characters, cut before a scene heading where it can."""
    limit = limit or PART_CHARS
    parts, current, size = [], [], 0
    for beat in beats:
        length = len(beat['text']) + 8
        if current and size + length > limit and (beat['kind'] == 'scene' or size + length > limit * 1.25):
            parts.append(current)
            current, size = [], 0
        current.append(beat)
        size += length
    if current:
        parts.append(current)
    # A part of headings only says nothing to shoot: it goes with the next part.
    merged = []
    for part in parts:
        if merged and all(b['kind'] in ('scene', 'note') for b in merged[-1]):
            merged[-1] = merged[-1] + part
        else:
            merged.append(part)
    return merged


def split_parts(text, limit=None):
    """The script in the parts the model is asked about, as text (for counting parts before the first answer)."""
    return ['\n'.join(b['text'] for b in part) for part in split_beats(parse_beats(text), limit)]


# Asking the model -------------------------------------------------------------------------------------------
FRAMING_WORDS = ('远景', '全景', '中景', '近景', '特写', 'Long shot', 'Full shot', 'Medium shot', 'Medium close-up', 'Close-up')
# The five sizes are kept as these English words, whatever language the script or the page is in: they go into the
# video model's prompt (written in English), and the page shows them in its own language. 近景 is a medium close-up
# in Chinese film usage, not a close-up. Any other size someone types is kept as typed.
FRAMINGS = {'远景': 'Long shot', '全景': 'Full shot', '中景': 'Medium shot', '近景': 'Medium close-up', '特写': 'Close-up'}
_FRAMING_KEYS = {_plain_word: english for _plain_word, english in
                 [(w, e) for w, e in FRAMINGS.items()] + [(e.casefold().replace(' ', '').replace('-', ''), e) for e in FRAMINGS.values()]
                 + [('closeup', 'Close-up'), ('cu', 'Close-up'), ('mcu', 'Medium close-up'), ('ms', 'Medium shot'), ('ls', 'Long shot'),
                    ('ws', 'Long shot'), ('wideshot', 'Long shot'), ('fs', 'Full shot'), ('mediumcloseup', 'Medium close-up')]}


def framing(value):
    """A shot size as kept: one of the five English sizes when it names one (远景, Close-up, MCU…), else as written."""
    text = _text(value)
    return _FRAMING_KEYS.get(text.casefold().replace(' ', '').replace('-', '').translate(SIMPLE), text)


def _schema(count, words, least):
    row = dict(type='object', additionalProperties=False, required=['line', 'same', 'framing', 'action'], properties=dict(
        line=dict(type='integer', minimum=1, maximum=count),
        same=dict(type='boolean'),
        framing=dict(type='string', enum=list(words)),
        action=dict(type='string', minLength=1, maxLength=200),
        camera=dict(type='string', maxLength=80)))
    return dict(type='object', additionalProperties=False, required=['shots'],
                properties=dict(shots=dict(type='array', minItems=least, maxItems=count, items=row)))


def _numbered(beats, chinese):
    """The beats as the model reads them, and the indexes of the numbered ones. Only what is to be shot has a number,
    counted from 1: the local model counts its own answers whatever the numbers say, and a heading with a number moved
    every line after it."""
    rows, things = [], []
    for index, beat in enumerate(beats):
        if beat['kind'] == 'scene' or _is_field(beat):
            rows.append(prompts.SCENE_ROW[chinese] % beat['text'])
            continue
        if _only_a_note(beat):
            continue
        things.append(index)
        if beat['kind'] == 'line':
            how = prompts.HOW[chinese] % beat['how'] if beat.get('how') else ''
            text = prompts.LINE_ROW[chinese] % (beat['who'], how, beat['text'])
        else:
            text = beat['text']
        rows.append('[%d] %s' % (len(things), text))
    return '\n'.join(rows), things


MIN_SHOT_SECONDS = 2
ASKED_LINES = 12        # lines in one question: their descriptions fit the reply's 1500 tokens (28 did not)
SHOT_LINES = 1          # spoken lines in one shot, where the script does not say that several are in one
ONE_SHOT = 5            # the heading of a shot with a size of its own, or no more seconds than this, is of one shot and not of several
PLACE_CHARS = 20        # a scene heading's words for the place are no longer than this
PLACE_ENDS = prompts.CHINESE_PLACE + '家宅'       # what follows a word that ends so is not more of the place


def _questions(beats):
    """One part in runs of at most ASKED_LINES lines, each with the heading of the scene it starts in: (beats, the index
    of the run's first beat in the part, how many beats before it are the repeated heading)."""
    runs, start, count, heading, last = [], 0, 0, None, None
    for index, beat in enumerate(beats):
        if beat['kind'] != 'scene' and not _only_a_note(beat):
            if count == ASKED_LINES:
                at = index
                while beats[at - 1]['kind'] == 'scene':
                    at -= 1
                runs.append((beats[start:at], start, last))
                start, count, last = at, 0, heading if at == index else None
            count += 1
        if beat['kind'] == 'scene':
            heading = beat
    runs.append((beats[start:], start, last))
    return [([context, *run] if context else run, first, 1 if context else 0) for run, first, context in runs]


def ask_part(beats, ask, *, names=()):
    """One part through the local model: (shots, None) or (None, Problem). The model writes what is seen in every line of
    the script, one by one; which line is in which shot, their order and who says what are the script's own."""
    shots = []
    for run, first, repeated in _questions(beats):
        answers, problem = _ask_lines(run, ask, names)
        if problem is not None:
            return None, problem
        for shot in _shots(answers, run, beats, names):
            shots.append(dict(shot, beats=[n - repeated + first for n in shot['beats']]))
    return shots, None


def _ask_lines(beats, ask, names):
    """{the index of a beat: what the model wrote for it}, or a Problem."""
    from .agent import builtin_director
    text = ''.join(b['text'] for b in beats)
    chinese = bool(CJK_TEXT.search(text)) and not KANA.search(text)
    words = FRAMING_WORDS[:5] if chinese else FRAMING_WORDS[5:]
    rows, things = _numbered(beats, chinese)
    count = len(things)
    if not count:
        return {}, None
    # Said as what to write, never as what to leave out: the local model copies what a prompt names, even in a "no".
    who = (prompts.PEOPLE[chinese] % ('、' if chinese else ', ').join(names)) if names else ''
    prompt = prompts.EVERY_LINE[chinese] % (count, count, ('、' if chinese else ', ').join(words), who, rows)
    for least in (count, count, 1):     # the last time an answer with fewer entries is taken too: _shots has the script's words for the rest
        try:
            answer = builtin_director._ask(ask, prompt, [], _schema(count, words, least), tell_cancelled=True)
        except builtin_director.QuestionCancelled:
            return None, _problem('stopped')     # cancelled in the job list: the same as Cancel on the card
        if answer is not None:
            found = {}
            for row in answer['shots']:
                found.setdefault(things[row['line'] - 1], row)
            return found, None
    return None, builtin_director.Problem('plan_failed', '')


def _shots(answers, beats, part, names=()):
    """The lines of one question as shots. An action is a shot. A line someone says joins the shot before it when that shows what
    they do (somebody raises a hand and speaks: one shot, not two), or when the model has them in one shot: at most SHOT_LINES of
    them, and never over a scene heading. What the script itself has under the heading of one shot is one shot."""
    heard = [dict(who=b['who'], line=b['text']) for b in part if b['kind'] == 'line']
    names = {*names, *speakers(part)}
    shots, whole, under = [], False, None
    for index, beat in enumerate(beats):
        if beat['kind'] == 'scene':
            whole, under = bool(beat.get('shot') and (beat.get('framing') or 0 < beat.get('seconds', 0) <= ONE_SHOT)), None
            continue
        if _only_a_note(beat):
            continue
        row, line = answers.get(index) or {}, beat['kind'] == 'line'
        text = re.sub(r'^\s*(?:\[[^\]]{1,8}\]\s*)+', '', _text(row.get('action')))     # "[line] KAI: ...", copied from the question
        if line:
            text = _line_shown(text, beat, heard)
            if any(b['kind'] == 'action' and _seen(b['text'], text, names) > .5 for b in part):
                text = ''                                           # what another line shows
        elif not _all_seen(beat['text'], text, names):
            text = beat['text']
        before = shots[-1] if shots else None
        joins = line and before and before['beats'][-1] == index and before['said'] < SHOT_LINES and (
            row.get('same') or not before['said'] and _named(beat['who'], beats[index - 1]['text']) and not _heard_only(beat))
        if joins or whole and under is before and before:
            before['beats'].append(index + 1)
            before['said'] += int(line)
            before['action'] = _then(before['action'], text) if text else before['action']
            continue
        shots.append(dict(beats=[index + 1], said=int(line), framing=row.get('framing') or 'Medium shot', action=text, camera=row.get('camera', '')))
        under = shots[-1]
    return [{k: v for k, v in shot.items() if k != 'said'} for shot in shots]


def _line_shown(text, beat, heard):
    """What the model wrote for a line someone says, without the words said; '' when that is only who speaks."""
    who = beat['who']
    text = re.sub(r'^%s\s*(?:[（(][^）)]*[）)]\s*)?[：:]\s*' % re.escape(who), '', text, flags=re.I)
    if not text:
        return ''
    for said in {beat['text'], *(h['line'] for h in heard)}:         # quoted without a colon (describe has the others): 父亲说‘我回来了’
        words = said.strip(QUOTES).rstrip(STOPS)
        if words:
            quoted = r'(?:([说问喊答道])|\b(says|said|asks|shouts|replies)\b)?\s*[%s]%s[%s，,]*[%s]' % (QUOTES, re.escape(words), re.escape(STOPS), QUOTES)
            text = re.sub(quoted, lambda m: m[0] if text[:m.start()].rstrip().endswith((':', '：')) else '说话' if m[1] else 'speaks' if m[2] else '', text)
    if not text.strip():
        return ''
    text = describe(text, [], [dict(who=who, line=beat['text'])], heard)
    # The colon a quote was taken from: what follows it would read as the words said.
    text = re.sub(r'\s*(?:：[\s.,，。]*|:(?:\s*[.,，。]|\s{2,}|\s*$))\s*', '，' if CJK_TEXT.search(text) else '. ', text).strip(' ，')
    return '' if text.rstrip(STOPS) in (who, who + '说话', who + ' speaks') else text


ABBREVIATIONS = {'mr', 'mrs', 'ms', 'dr', 'st', 'jr', 'sr', 'vs'}


def _nameless(text, names):
    """A text with a line break for every name in it; a name in letters is a whole word (Ben, not bends)."""
    for name in sorted(filter(None, names), key=len, reverse=True):
        text = re.sub(r'(?<![A-Za-z])%s(?![A-Za-z])' % re.escape(name), '\n', text, flags=re.I)
    return text


def _words(text, names=()):
    """What a text is compared by: pairs of characters in Chinese, words of four letters or more otherwise; the short ones
    when there are no others. Without the names, which say who it is about and not what happens."""
    text = _nameless(text, names).casefold()
    if CJK_TEXT.search(text):
        pieces = [piece for piece in (re.sub(r'[\W_]+', '', part) for part in text.split('\n')) if piece]
        return {piece[i:i + 2] for piece in pieces for i in range(max(1, len(piece) - 1))}
    words = [word for word in re.split(r'[\W_]+', text) if word and word not in ABBREVIATIONS]
    return {word[:5] for word in words if len(word) > 3} or set(words)


def _share(known, description):
    """How many of these words, 0 to 1, a description has."""
    text = description.casefold()
    plain, has = re.sub(r'[\W_]+', '', text), {word[:5] for word in re.split(r'[\W_]+', text)}
    return sum(word in plain if CJK_TEXT.search(word) else word in has for word in known) / len(known)


def _seen(script, description, names=()):
    """How much of the script's words, 0 to 1, a description has."""
    known = _words(script, names) or _words(script)
    return _share(known, description) if known else 1


def _all_seen(script, description, names=()):
    """Whether a description shows every sentence of the script's action, by the words they share. It is short, and of an
    action of several sentences the local model may write only one; the script's own words are used then. What the
    sentences have in common (沈博士 in "沈博士合上本子。沈博士叹气。") does not tell that both are there."""
    # The names go before the sentences are told apart: DR. LEE has a stop.
    sentences = [words for words in map(_words, SENTENCE.split(_nameless(script, names))) if words]
    if not sentences:
        return _seen(script, description) >= .25
    for i, words in enumerate(sentences):
        own = words - set().union(*sentences[:i], *sentences[i + 1:]) or words
        if _share(own, description) < .25:
            return False
    return True


def _is_field(beat):
    """Whether an action beat is a field of the script with nothing to see, which tells about the scene: 时间：清晨."""
    match = LINE.match(beat['text']) if beat['kind'] == 'action' else None
    return bool(match) and _label(match[1]) in NOT_SPEAKERS - SEEN_FIELDS - PICTURE_LABELS


def _only_a_note(beat):
    """Whether an action beat shows nothing: a field of the script (时间：清晨, 备注：……, 时间： with nothing after it), the
    title, a rule (---), or a cue (淡出, CUT TO:, （完）)."""
    if beat['kind'] != 'action':
        return beat['kind'] == 'note'
    words = re.sub(r'^[\W_]+|[\W_]+$', '', beat['text'])
    return (not words or bool(beat.get('title')) or bool(CUES.fullmatch(words)) or words.casefold() in NOT_SPEAKERS
            or _is_field(beat))


def _with_every_beat(shots, beats):
    """Each shot's beat numbers, with any line or action the model left out of every shot added to the shot before
    it (or the first shot), so nothing the script says or shows is dropped from the table."""
    numbers = [sorted({n for n in shot.get('beats') or [] if 0 < n <= len(beats)}) for shot in shots]
    used = {n for row in numbers for n in row}
    for n, beat in enumerate(beats, 1):
        if beat['kind'] != 'scene' and not _only_a_note(beat) and n not in used and numbers:
            before = [i for i, row in enumerate(numbers) if row and row[0] < n]
            numbers[before[-1] if before else 0].append(n)
    return [sorted(row) for row in numbers]


def _then(first, second):
    """Two sentences as one text."""
    first = _text(first)
    if not first:
        return second
    chinese = bool(CJK_TEXT.search(first))
    return first + ('' if first[-1] in STOPS else '。' if chinese else '.') + ('' if chinese else ' ') + second


def _named(name, text):
    """Whether a known name appears in a shot's text. Only names of two characters or more are looked for: a
    one-character name (林) is part of too many words (树林) and counts only as the speaker of a line. A speaker in capitals is
    written otherwise where they do something: ANNA is Anna there, and MR. COLE is Cole."""
    if len(name) < 2 or name in text:
        return len(name) >= 2
    if not name.isupper() or not re.match('[A-Z]', name):
        return False
    bare = re.sub(r"^(?:MRS?|MS|MISS|DR|PROF|SIR|MADAM)\b\.?\s*", '', name) or name
    # Somebody called by what they are is written small, after a word that points at them: ASSISTANT, an assistant.
    return any(found[1] or found[2][0].isupper() for found in re.finditer(
        r'(?<![A-Za-z])((?:an?|the|his|her|their|another)\s)?(%s)(?![A-Za-z])' % re.escape(bare), text, re.I))


STOPS = '。！？!?.…'
CJK_TEXT = re.compile(r'[\u3400-\u9fff]')
# Hiragana and katakana themselves: not the middle dot (・) or the long mark (ー), which Chinese names use too.
KANA = re.compile(r'[\u3041-\u3096\u30a1-\u30fa]')
QUOTES = '“”「」『』‘’"\''
# What is left of "陈叔：" or "Lin says:" once the words after it are taken out (a speaker's tag ending in a colon).
SAID = re.compile(r'([\s，,、]*)([^\s，,。！？!?：:]{0,12}?)\s*(?:says|asks|shouts|replies)?\s*[：:]\s*$', re.I)
# "对许晴说：" once the words are out: the sentence says someone speaks, as the design's example does.
SPOKE = re.compile(r'(说|问|喊|答)\s*[：:]\s*$')
# "许晴问陈叔：" once the words are out: who asks whom stays, without the colon.
SPOKE_TO = re.compile(r'((?:说|问|喊|答|道)[^\s，,。！？!?：:]{1,6})\s*[：:]\s*$')


# Speech written into a description: a colon, then words in quotes (陈叔答：‘有。他上船前……’).
QUOTED_SPEECH = re.compile(r'[：:]\s*[‘“「『"\'][^’”」』"\']*[’”」』"\']?')


def _shared(text, line):
    """The longest stretch of `line` that `text` also has."""
    best, ends = '', [0] * (len(line) + 1)
    for a in text:
        previous = 0
        for j, b in enumerate(line, 1):
            keep = ends[j]
            ends[j] = previous + 1 if a == b else 0
            if ends[j] > len(best):
                best = line[j - ends[j]:j]
            previous = keep
    return best


def _long(stretch):
    """Long enough to be a line someone says rather than a word they share: six characters of Chinese, or twelve."""
    return len(stretch.strip(' ，,。.！!？?…')) >= (6 if CJK_TEXT.search(stretch) else 12)


def _speaking(lines, chinese, toward=None):
    """A description of a shot that only has someone speaking, in the script's language: who speaks, how when the
    script says (its words in brackets), and to whom."""
    side = 1 if chinese else 0
    people = [l['who'] for l in lines if l['who'] and not _heard_only(l) and not _thought(l)]
    people = list(dict.fromkeys(people))
    if not people and any(map(_thought, lines)):
        return ''               # rows_from_shots says it of them
    if len(people) > 1:
        return fill(SPEAKING_TWO[side], dict(first=people[0], second=people[1]))
    if not people:
        return SPEAKING_VOICE[side]
    # The manner in brackets is written in the Chinese sentence only; the English one says who speaks and to whom.
    how = next((l.get('how') for l in lines if l.get('who') == people[0] and l.get('how')), '') if chinese else ''
    if toward:
        pair = (SPEAKING_TO_AFTER if len(how) > 2 else SPEAKING_TO_HOW) if how else SPEAKING_TO
    else:
        pair = SPEAKING_HOW if how else SPEAKING
    return fill(pair[side], dict(who=people[0], how=how, toward=toward))


def _new_place(beats, index):
    """Whether the beat at `index` begins another scene: a heading does, a shot's heading only when it names another place."""
    beat = beats[index]
    if beat['kind'] != 'scene' or not beat.get('shot'):
        return beat['kind'] == 'scene'
    before = next((b for b in reversed(beats[:index]) if b['kind'] == 'scene' and (b.get('where') or not b.get('shot'))), None)
    return bool(beat.get('where')) and (before is None or beat['where'] != before.get('where'))


def _toward(lines, beats, numbers, names):
    """Whom the shot's first speaker speaks to: a known name the line calls, when they are there or called at its beginning or end,
    else whoever speaks next to it in the same scene (the line before, then the line after). Somebody who has yet to come in is
    nobody to speak to."""
    if not lines or _heard_only(lines[0]) or _thought(lines[0]):
        return None
    who, said = lines[0]['who'], lines[0]['line']
    first, last = min(numbers), max(numbers)
    start = next((i for i in range(first - 1, -1, -1) if _new_place(beats, i)), 0)
    end = next((i for i in range(last, len(beats)) if _new_place(beats, i)), len(beats))
    there = lambda name, until: any(b.get('who') == name and not (b['kind'] == 'line' and _heard_only(b)) or b['kind'] == 'action' and _named(name, b['text'])
                                      for b in beats[start:until])
    bare = said.strip(QUOTES + STOPS + '，, ')
    for name in names:
        # Called by the whole name, 何小禾 by the given name alone (小禾，带我去仓库。), or 许晓 as 小许 when nobody else is a 许.
        called = name if _named(name, said) else name[1:] if len(name) == 3 and CJK_TEXT.match(name) else ''
        if (not called or called not in bare) and bare[:1] in ('小', '老', '阿') and bare[1:2] == name[:1] and sum(other[:1] == name[:1] for other in names) == 1:
            called = bare[:2]
        # Not 陈叔在哪？, which speaks of him to somebody else.
        calls = called and re.search(r'^%s(?:$|[\s，,！!？?、…])|[\s，,！!？?、…]%s$' % (re.escape(called), re.escape(called)), bare)
        if called and name != who and not is_voice(name) and (calls or called == name and there(name, last)):
            return name
    for at in (*range(first - 2, start - 1, -1), *range(last, end)):
        beat = beats[at]
        if beat['kind'] == 'line' and beat['who'] != who and not _heard_only(beat):
            # After it: they come in first, and then speak.
            comes = at >= last and any(b['kind'] == 'action' and _named(beat['who'], b['text']) for b in beats[last:at])
            if not comes or there(beat['who'], last):
                return beat['who']
    # Nobody else says a word here: whoever is there with them, when that is one person.
    others = [name for name in names if name != who and not is_voice(name) and there(name, last)]
    return others[0] if len(others) == 1 else None


SIDE = r'(?:画面|镜头|最)?(左|右|中间|中央|正中)(?![手脚眼脸肩腿耳臂胳膝])'
# Where somebody is, not what they hold there or look at: 刀放在右手, 看到左边的车 and 不在左边 say nothing of it.
IS_ON = re.compile(r'[^把的将]{0,4}?(?<![看听见想说得找碰不没])[在从到坐站]' + SIDE)
GOES = re.compile(r'(?:[走跑回退移挪冲站坐来][到向出]|离开|出门)(?:%s)?' % SIDE)      # without a side: no longer where they were


def _sides(beats, names):
    """{name: '左' | '右' | '中'} as the actions of the scene these beats end in say it last: 郑凯在左，右边的陈木生。 Who goes from one
    side to the other is on the second, and who goes somewhere else is on none."""
    start = next((i for i in range(len(beats) - 1, -1, -1) if _new_place(beats, i)), 0)
    found = {}
    people = '|'.join(re.escape(name) for name in sorted(names, key=len, reverse=True) if len(name) > 1)      # as _named: 林 is in 树林 too
    for beat in beats[start:] if people else []:
        if beat['kind'] != 'action':
            continue
        who = None
        for clause, stop in re.findall(r'([^，,。；！？]+)([，,。；！？]?)', beat['text'][:400]):
            # What stands before the first name is of who the clause before is about; what follows a name is of that one.
            before, *parts = re.split('(%s)' % people, clause)
            for name, words, said in [(who, before, False), *((name, words, True) for name, words in zip(parts[::2], parts[1::2]))]:
                at = said and (re.search(r'(左|右|中间)[边侧]?的?$', before) or IS_ON.match(words))
                before = words
                if not name:
                    continue
                side = at and at[1]
                for went in GOES.finditer(words):
                    side = went[1]
                    found.pop(name, None)
                if side:
                    found[name] = side.replace('正', '')[0]
                who = name
            if stop not in '，,':
                who = None
    return found


def _sided(action, cast, beats, names):
    """A description of somebody speaking, with who in it is on which side, where its words do not say so themselves. Without, two
    people change places from one shot to the next."""
    if not CJK_TEXT.search(action) or KANA.search(action):
        return action
    sides = _sides(beats, names)
    told = _sides([dict(kind='action', text=action)], names)
    words = [prompts.SIDES[sides[name]].format(who=name) for name in dict.fromkeys(cast) if name in sides and name not in told]
    return _then(action, '，'.join(words)) if words else action


def _cleaned(text, speakers):
    """What is left of a description once words are taken out: no empty quotes, no colon before a comma, no bare
    speaker's tag. speakers: who says the part's lines; a colon after anything else ("许晴望向窗外：") loses only the
    colon, the action before it stays."""
    text = re.sub(r'[：:]\s*([，,。])', r'\1', text)          # "问：，许晴未答" once the words are out
    text = re.sub('[%s]{2}' % re.escape(QUOTES), '', text)   # quotes left empty
    if speakers:
        text = SPOKE.sub(lambda m: '说话', text)
        text = SPOKE_TO.sub(lambda m: m.group(1), text)
        text = SAID.sub(lambda m: '' if _tag(m.group(2), speakers) else m.group(1) + m.group(2), text)
    return text.strip(' ，,、：:;；' + QUOTES)


def _tag(words, speakers):
    """Whether the words before a colon only name who speaks: a speaker, or a speaker and a word or two of how."""
    words = words.strip().lower()
    return not words or any(words == who.lower() or (words.startswith(who.lower()) and len(words) - len(who) <= 2)
                            for who in speakers if who)


def _wording(text):
    """Enough of the model's own words to be a description: four letters or characters."""
    return len(re.sub(r'[\W_]', '', text)) >= 4


def describe(action, covered, lines, heard=(), toward=None):
    """The description column: what the shot shows, never the words someone says (4.1; it goes into the video
    prompt). Measured on the local model: for a shot that is mostly a line it writes the line itself, word for word.
    Any line of the shot is taken out of the model's sentence; when little is left, the script's own action text for
    the shot takes its place, else who speaks to whom, in the script's language. heard: every line of the part, for a
    description that quotes a line another shot of the part has."""
    text = _text(action)
    spoken = sorted({l['line'] for l in [*lines, *heard] if l.get('line')}, key=len, reverse=True)
    speakers = {l['who'] for l in [*lines, *heard] if l.get('line') and l.get('who')}
    # Words quoted after a colon when they are a line, or share a long stretch with one (an abridged line); a quote
    # that is no one's line (a sign, a letter's first word) stays.
    def quoted(match):
        words = match.group(0).lstrip('：: ').strip(QUOTES + ' ').rstrip(STOPS)
        said = any(words == line.strip(QUOTES).rstrip(STOPS) or _long(_shared(words, line)) for line in spoken)
        return '：' if said else match.group(0)
    text = QUOTED_SPEECH.sub(quoted, text)
    for line in spoken:
        for form in (line, line.strip(QUOTES), line.rstrip(STOPS)):    # the whole line first
            if len(form) < 2 or form not in text:
                continue
            if _long(form):
                text = text.replace(form, '')
                continue
            # A short line ("下雨了", "门开了") is taken out only where it is speech: after a colon, or when the
            # description is the line and nothing more.
            said = re.sub(r'([：:]\s*[%s]?)%s' % (re.escape(QUOTES), re.escape(form)), r'\1', text)
            if said != text or not _wording(_cleaned(text.replace(form, ''), speakers)):
                text = said if said != text else text.replace(form, '')
    # A line cut short or quoted in part (the model abridges long ones).
    for line in spoken:
        stretch = _shared(text, line)
        while stretch and _long(stretch):
            text = text.replace(stretch, '')
            stretch = _shared(text, line)
    text = _cleaned(text, speakers)
    if text in {'%s说话' % l['who'] for l in lines}:     # "许晴喊：" with nothing after it says no more than the line
        text = ''
    if _wording(text):
        return text
    own = ' '.join(b['text'] for b in covered if b['kind'] == 'action').strip()
    if own:
        return own
    # Chinese when the lines are written in Chinese characters; any other script (Japanese with its kana, Korean, the
    # languages written in letters) gets the English sentence.
    words = ' '.join(l.get('line', '') for l in lines) + action
    chinese = bool(CJK_TEXT.search(words)) and not KANA.search(words)
    return _speaking(lines, chinese, toward) if lines else text


CLAUSES = re.compile(r'[，,。.;；！!？?、]+')
WIDE = ('Long shot', 'Full shot')


LETTERS_A_SECOND = 5     # how fast somebody speaks Chinese in a short drama, its stops not counted
AFTER_WORDS = .3         # and how long the shot stays after the last of them
SPOKEN_SHOT = 3          # the shortest shot somebody speaks Chinese in: after a word or two the other is still seen to take it in


def _spoken_seconds(line):
    """How long a line takes to say, with the moment after it: in Chinese LETTERS_A_SECOND and AFTER_WORDS, none for somebody cut short
    (不信我现在对天发——); in Japanese four characters a second, else two and a half words, and a second to react."""
    if CJK_TEXT.search(line) and not KANA.search(line):
        letters = len(re.findall(r'[^\W_]', line))
        return letters / LETTERS_A_SECOND + (0 if line.rstrip(QUOTES + ' ').endswith(('—', '-')) else AFTER_WORDS)
    return (len(line) / 4 if CJK_TEXT.search(line) else len(line.split()) / 2.5) + 1


def _in_chinese(line):
    return bool(CJK_TEXT.search(line['line'])) and not KANA.search(line['line'])


def _said_seconds(lines, react=True):
    """How long these lines take one after the other: a moment after each in Chinese, a second after the last otherwise (not with
    `react` False: what the words alone need)."""
    return sum(_spoken_seconds(l['line']) for l in lines) - sum(1 for l in (lines[:-1] if react else lines) if not _in_chinese(l))


def _shot_seconds(given, lines, actions, description, size):
    """The length of a shot the model gave none for, from the script: the lines read aloud (_spoken_seconds);
    a shot without lines a second and a half for each thing it shows (a clause of the script's action, else of the
    description), three to six seconds, a second more for a wide shot that sets the place."""
    if given:
        return max(given, _half(_said_seconds(lines, react=False)))
    clauses = len([c for c in CLAUSES.split(actions or description) if c.strip()])
    shown = min(max(1.5 * clauses, 3), 6) + (1 if size in WIDE and not lines else 0)
    if lines:
        return _half(max(_said_seconds(lines), SPOKEN_SHOT if any(map(_in_chinese, lines)) else MIN_SHOT_SECONDS, shown if actions else 0))
    return _half(shown)


def _share_out(total, lengths, least):
    """The lengths of the shots under one heading, so that together they take the time the script gives them (镜1（约12秒）): each as
    much longer or shorter as the others, none under what its words take, in half seconds. More when the words need more."""
    shown, needed = sum(lengths), sum(least)
    if shown <= total:
        shares = [length * total / shown for length in lengths]
    else:
        room = max(0, total - needed) / max(shown - needed, .01)
        shares = [low + (length - low) * room for length, low in zip(lengths, least)]
    shares = [max(low, math.floor(share * 2) / 2) for share, low in zip(shares, least)]
    while sum(shares) + .5 <= total:         # what the half seconds left over goes to the shots that are shortest for what they show
        at = min(range(len(shares)), key=lambda i: shares[i] / lengths[i])
        shares[at] += .5
    return shares


def _half(seconds):
    """To the half second above."""
    return math.ceil(seconds * 2) / 2


def _size(given, lines, cast, opening, acted=False):
    """The shot size. Measured on the local model: it answers a medium shot for most shots whatever they show (27 of
    36 on the test episode), and asked to choose by what the shot shows it groups the lines worse. So a medium shot
    is read as no choice and the size follows what the shot shows: someone speaking a medium close-up, the first shot
    of a scene a full shot that sets the place, a shot with no one in it a close-up of the thing it shows. Any other
    size the model answered stays."""
    if given != 'Medium shot':
        return given
    if any(not _heard_only(l) for l in lines):
        # Somebody who does something and speaks is seen doing it.
        return given if acted else 'Medium close-up'
    if opening:
        return 'Full shot'
    if not cast:
        return 'Close-up'
    return given


def scene_place(heading, names=()):
    """(time, place) of a scene heading as words for a picture, '' for what it does not say or is not known to be one:
    第一场 清晨 海边码头 -> 清晨, 海边码头; INT. DINER - NIGHT -> night, diner; 第二场 重逢 -> nothing. names: people of the
    script, who may stand in a heading after the place. A heading that is not numbered as a scene may be the title or a
    direction (# 老人与海, 【镜头推向窗外】): its place counts only with a time or a side."""
    text = re.sub(r'^[\s*_#【]+|[\s*_】]+$', '', heading[:200])      # a longer one is no heading
    english = re.match(r'(INT\.?\s*/\s*EXT|EXT\.?\s*/\s*INT|INT|EXT)\.\s*(.*)$', text, re.I)
    if english:
        side = {'INT': prompts.INDOORS, 'EXT': prompts.OUTDOORS}.get(english[1].upper())
        parts = [part.strip(' .-–—') for part in re.split(r'\s+[-–—]+\s+|\s*[–—]\s*|\s+/\s+', re.sub(r'[（(][^）)]*[）)]', '', english[2]))]
        parts = [part for part in parts if part and not re.fullmatch(prompts.ENGLISH_WHEN, part, re.I)]
        time = next((part.lower() for part in parts if part.lower() in prompts.ENGLISH_TIMES), '')
        place = ', '.join(part.lower() if part.isupper() else part for part in parts if part.lower() not in prompts.ENGLISH_TIMES)
        return time, place or (side[0] if side else '')
    if not CJK_TEXT.search(text) or KANA.search(text):
        return '', ''
    number = re.match(r'(?:第\s*[0-9一二三四五六七八九十百零〇两]+\s*(?:[场場]戏?|幕|(集))|[场場]景?\s*[0-9一二三四五六七八九十百零〇两]+'
                      r'|[0-9]+\s*[-－–—]\s*[0-9]+\s*[、.．]?|[0-9]+\s*[、.．])', text)
    numbered = bool(number) and not number[1]
    text = text[number.end():] if number else text
    text = re.split(r'(?:人物?|角色|出场(?:人物)?)\s*[：:]', re.sub(r'[（(][^）)]*[）)]', ' ', text))[0]
    time, side, place = '', None, []
    for word in re.split(r'[\s/／、,，。.·|：:\-–—]+', text):
        both = re.fullmatch(r'([日夜晨昏晚])([内內外])', word)
        for word in both.groups() if both else (word,):
            if word in prompts.CHINESE_TIMES:
                time = time or prompts.CHINESE_TIMES[word]
            elif word in prompts.CHINESE_SIDES:
                side = side or prompts.CHINESE_SIDES[word]
            elif word in names or place and place[-1][-1] in PLACE_ENDS and word[-1:] not in tuple(PLACE_ENDS):
                continue                                            # who is in it: 客厅 小满 橘猫
            elif word and word not in ('地点', '时间', '场景') and not re.fullmatch(prompts.CHINESE_WHEN, word):
                place.append(word)
    place = ''.join(place)
    if len(place) > PLACE_CHARS or not (time or side) and (not numbered or place[-1:] not in tuple(prompts.CHINESE_PLACE)
                                                           or place.endswith(prompts.CHINESE_NO_PLACE)):
        place = ''
    return time, place or (side[1] if side else '')


def _placed(action, heading, names=()):
    """What a shot shows with its scene's time and place before it."""
    return _place_before(action, heading, names)[0] + action


def _place_before(action, heading, names=()):
    """The scene's time and place as they stand before what a shot shows, each only when the words do not have it yet; and, where the place's
    looks are among them, those words with and without the looks (shot_request leaves them out for a picture of the place)."""
    time, place, *looks = heading if isinstance(heading, tuple) else scene_place(heading or '', names)

    def written(words):         # whole words where a language has them: "birthday" does not say it is day
        edge = '' if CJK_TEXT.search(words) else r'\b'
        return bool(re.search(edge + re.escape(words) + edge, action, re.I))
    place = '' if place and written(place) else place
    time = '' if time and written('夜' if time == '夜晚' else time) else time
    # What the script's list says the place looks like: every shot is made on its own, and would have another door.
    looks = ''.join(looks) if not any(map(written, looks)) else ''
    chinese = bool(CJK_TEXT.search(time or place or looks))
    where = [word for word in ((time, place, looks) if chinese else (place, looks, time)) if word]

    def said(words):
        words = prompts.PLACE_COMMA[chinese].join(words)
        return prompts.PLACED[chinese] % (words[0].upper() + words[1:]) if words else ''
    head = said(where)
    return head, dict(said=head, plain=said([word for word in where if word is not looks])) if looks else None


def _says_where(beats, before=None):
    """What the last heading of these beats says of the time and the place (_placed), `before` without one."""
    return next((b.get('where') or b['text'] for b in reversed(beats) if b['kind'] == 'scene' and (b.get('where') or not b.get('shot')
                                                                                                     and SCENE.match(b['text'].lstrip('*_ ')))), before)


def rows_from_shots(shots, beats, names, scene=None):
    """The model's shots -> table rows: the lines are the beats' own words; the cast are the speakers and the known
    names in the shot's beats. scene: the heading of the scene the beats begin in, when it is not among them. What the heading
    of a shot and the lines under it give (its length, size, camera, sound) is the shot's."""
    rows, headed = [], {}
    heard = [dict(who=b['who'], line=b['text']) for b in beats if b['kind'] == 'line']
    for shot, numbers in zip(shots, _with_every_beat(shots, beats)):
        covered = [beats[n - 1] for n in numbers]
        lines = [dict(who=b['who'], line=b['text'], **({'how': b['how']} if b.get('how') else {})) for b in covered if b['kind'] == 'line']
        # A voice-over of somebody who is in the scene is heard over their own picture.
        start = next((i for i in range(min(numbers) - 1, -1, -1) if _new_place(beats, i)), 0)
        seen = ' '.join(b['text'] for b in beats[start:max(numbers)] if b['kind'] == 'action')
        lines = [dict(l, seen=True) if layout.voice_over(l.get('how')) and not is_voice(l['who']) and _named(l['who'], seen) else l for l in lines]
        text = ' '.join(b['text'] for b in covered if b['kind'] == 'action') + ' ' + shot.get('action', '')
        action = describe(shot.get('action'), covered, lines, heard, _toward(lines, beats, numbers, names))
        actions = ' '.join(b['text'] for b in covered if b['kind'] == 'action')
        for who in _silent(lines, actions):
            side = bool(CJK_TEXT.search(''.join(l['line'] for l in lines)))
            face = layout.besides_voice(next(l.get('how') for l in lines if l['who'] == who))
            action = (action.rstrip(STOPS + ' ') + '。.'[not side] + ' '[side:] if action else '') + fill(prompts.LIPS_CLOSED[side], dict(who=who)) + (prompts.PLACE_COMMA[side] + face if face else '')
        # Everyone the description names is in the shot: a reference picture goes only to the cast.
        cast = [l['who'] for l in lines if not _heard_only(l)]
        cast += [name for name in names if not is_voice(name) and (_named(name, text) or _named(name, action))]
        heard_only = [l['who'] for l in lines if _heard_only(l) and not is_voice(l['who']) and l['who'] not in cast]
        first = min(numbers)
        before = first - 2
        while before >= 0 and beats[before]['kind'] == 'note':
            before -= 1
        # Under a shot's heading its fields stand before what is seen: 景别：近景.
        fields = next((i for i in range(before, -1, -1) if not _only_a_note(beats[i])), None)
        before = fields if fields is not None and beats[fields].get('shot') else before
        opening = before < 0 or _new_place(beats, before)
        given = next((framing(b['framing']) for b in covered if b['kind'] == 'action' and b.get('framing')), '')
        size = given or _size(framing(shot.get('framing', '')), lines, cast, opening, bool(actions))
        if lines:
            action = _sided(action, cast, beats[:max(numbers)], names)
        seconds = _shot_seconds(seconds_of(shot.get('seconds')), lines, actions, action, size)
        heading = next((i for i in range(first - 1, -1, -1) if beats[i]['kind'] == 'scene'), None)
        if heading is not None and beats[heading].get('shot'):
            headed.setdefault(heading, []).append(len(rows))
        head, place = _place_before(action, _says_where(beats[:first], scene), names)
        rows.append(dict(framing=size, action=head + action, **(dict(place=place) if place else {}),
                         lines=[{key: l[key] for key in l if key != 'seen'} for l in lines],
                         seconds=seconds_of(max(seconds, MIN_SHOT_SECONDS)), cast=list(dict.fromkeys(cast)),
                         camera=_text(shot.get('camera')), sound='', **(dict(heard=list(dict.fromkeys(heard_only))) if heard_only else {})))
    for heading, of in headed.items():
        given, row = beats[heading], rows[of[0]]
        row['framing'] = framing(given.get('framing', '')) or row['framing']
        if given.get('seconds'):
            least = [max(_half(_said_seconds(rows[i]['lines'], react=False)), SHORTEST_SECONDS if len(of) == 1 else MIN_SHOT_SECONDS) for i in of]
            for i, share in zip(of, _share_out(given['seconds'], [rows[i]['seconds'] for i in of], least)):
                rows[i]['seconds'] = seconds_of(share)
        if len(of) == 1:
            row.update(camera=given.get('camera') or row['camera'], sound=given.get('sound') or row['sound'])
    return rows


def plan_parts(text, ask, *, progress=None, stop=None, limit=None, skip=0, met=(), also=(), english=True):
    """Break a script that is not a table into rows, one question to the local model per part.

    progress(done, total, rows) is called after each part with that part's rows. skip: parts already broken down
    (continuing after a part that did not finish); met: names the earlier parts found. Returns (rows, people,
    problem): people is {name: {'look'}} from where the script introduces them; problem is None, or the Problem of
    the first part the model could not turn into shots (rows before it are kept). also: other texts of the script that
    go into its shots' prompts (its style), put into English with the first part asked. english=False: nothing is put
    into English here (the canvas does it once the rows are placed, canvas_script_routes)."""
    beats = parse_beats(text)
    names = list(dict.fromkeys([*met, *speakers(beats), *listed(beats)]))
    people = {name: dict(look=look) for name, look in looks(beats, names).items()}
    parts = split_beats(beats, limit)
    rows, scene = [], None
    for index, part in enumerate(parts):
        before = scene              # the scene this part begins in
        scene = _says_where(part, scene)
        if index < skip:
            continue
        if stop is not None and stop():
            return rows, people, _problem('stopped')
        if all(b['kind'] in ('scene', 'note') for b in part):
            found = []
        else:
            shots, problem = ask_part(part, ask, names=names)
            if problem is not None:
                return rows, people, problem
            found = rows_from_shots(shots, part, names, before)
            # The English for the video model's prompt (prompt_english): the shot cards show the script's language.
            if english:
                english_for(found, people, names, ask, also)
                also = ()
        rows += found
        if progress is not None:
            progress(index + 1, len(parts), found)
    return rows, people, None


def _said_over(line):
    """Whether the video model is told of the voice in words of its own (shot_request), not the script's."""
    return _thought(line) or layout.voice_over(line.get('how'))


def _in_parts(action, place):
    """The description as it is put into English: what stands before it of its place with and without the looks, and the rest, each by
    itself; whole where its place has no looks, or the words were changed since."""
    if isinstance(place, dict) and _text(place.get('said')) and action.startswith(place['said']):
        return [place['said'], _text(place.get('plain')), action[len(place['said']):]]
    return [action]


def prompt_texts(rows, people=None, names=()):
    """What a breakdown wrote that goes into a shot's prompt and is not English yet: descriptions, camera moves, how a
    line is said, the names and the people's looks."""
    from .prompt_english import needs
    texts = list(names)
    for row in rows:
        texts += [*_in_parts(row.get('action') or '', row.get('place')), row.get('camera') or '']
        texts += [line.get('how') or '' for line in row.get('lines') or [] if not _said_over(line) or layout.besides_voice(line['how'])]
        texts += [line.get('who') or '' for line in row.get('lines') or []]
    texts += [person.get('look') or '' for person in (people or {}).values()]
    return [t for t in dict.fromkeys(texts) if needs(t)]


def english_for(rows, people, names, ask, also=()):
    """Put a part's prompt texts into English (prompt_english), one more question to the local model; never fails the
    breakdown (a text left without English goes into the prompt as written)."""
    try:
        from .prompt_english import translate
        translate([*prompt_texts(rows, people, names), *also], ask, names=[n for n in names if not is_voice(n)],
                  about={n: (p or {}).get('look') for n, p in (people or {}).items()})
    except Exception:
        log.debug('[FreeVideo] No English for the prompt of this part', exc_info=True)


def _problem(code):
    from .agent import builtin_director
    return builtin_director.Problem(code, '')


# Names and the cast library ---------------------------------------------------------------------------------
# Writing whose words have no space between them, or whose endings are joined on: Chinese, Japanese, Korean, Thai.
RUNS_ON = re.compile('[\u0e00-\u0e7f\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U0003ffff]')


def _spelled(text):
    """A name as it is looked for inside another: casefold, its words kept apart."""
    text = unicodedata.normalize('NFKC', text or '').casefold()
    return ' '.join(''.join(' ' if unicodedata.category(c)[0] in 'PZSC' else c for c in text).split())


def _within(name, other):
    """Whether `name` stands in `other` (both _spelled): as whole words where words are kept apart by spaces (Ann is not in
    Joanna), anywhere in writing that runs on."""
    joined = lambda a, b: all(c.isalnum() and not RUNS_ON.match(c) for c in (a, b))
    at = other.find(name)
    while at >= 0:
        end = at + len(name)
        if not (at and joined(other[at - 1], name[0])) and not (end < len(other) and joined(name[-1], other[end])):
            return True
        at = other.find(name, at + 1)
    return False


NICKNAMES_ASKED, NICKNAMES_KNOWN = 12, 60       # people of a script asked about at once, and characters named in the question


def nicknames(names, cast_rows, ask, looks=None):
    """{name: the character of the library it may be a nickname of}, as the model that breaks the script down sees it; a
    person is asked before anything is linked. names: those match_names found nobody for. One that several cards go by is
    not among the answers: which of them it is, only the person knows."""
    from .agent import builtin_director
    cards = [r for r in cast_rows if isinstance(r, dict) and r.get('id') and r.get('name') and r.get('kind') == 'character'][:NICKNAMES_KNOWN]
    names = [n for n in names if _text(n) and not is_voice(n) and len(_near(n, cards)) < 2][:NICKNAMES_ASKED]
    called = {}
    for card in cards:
        called.setdefault(card['name'], card)
    if not names or not called:
        return {}
    chinese = bool(CJK_TEXT.search(''.join(names))) and not KANA.search(''.join(names))
    people = '\n'.join('%d. %s' % (n, name + (' (%s)' % looks[name][:80] if (looks or {}).get(name) else '')) for n, name in enumerate(names, 1))
    shape = dict(type='object', additionalProperties=False, required=['people'], properties=dict(people=dict(
        type='array', minItems=len(names), maxItems=len(names), items=dict(type='string', enum=[*called, 'nobody']))))
    answer = builtin_director._ask(ask, prompts.NICKNAMES[chinese] % (('、' if chinese else ', ').join(called), people), [], shape)
    return {name: called[who]['id'] for name, who in zip(names, (answer or {}).get('people') or []) if who in called}


def _near(name, cards):
    """The cards with a name that contains this one or is contained in it, or that goes by it too."""
    word, said = _plain(name), _spelled(name)
    return list(dict.fromkeys(r['id'] for r in cards for one in (r['name'], *(r.get('also') or [])) if len(_plain(one)) >= 2
                              and (word == _plain(one) or _within(said, _spelled(one)) or _within(_spelled(one), said)))) if len(word) >= 2 else []


def match_names(names, cast_rows):
    """Each name -> the id of the cast card it is, or None. Same name first (case, width, spaces and punctuation
    ignored), then the one card that also goes by it, then the one card with a name that contains it or is contained in it (two
    characters or more, whole words). Characters are preferred over settings and props of the same name."""
    order = {'character': 0, 'setting': 1, 'prop': 2}
    cards = sorted((r for r in cast_rows if isinstance(r, dict) and r.get('id') and r.get('name') and r.get('kind') != 'image'),
                   key=lambda r: order.get(r.get('kind'), 3))
    plain = [(_plain(r['name']), r['id']) for r in cards]
    found = {}
    for name in names:
        word = _plain(name)
        same = next((identity for card, identity in plain if word and card == word), None)
        if same is None and word:
            known = [r['id'] for r in cards if word in map(_plain, r.get('also') or [])]
            if known:
                found[name] = known[0] if len(known) == 1 else None
                continue
        if same is None and len(word) >= 2:
            near = _near(name, cards)
            same = near[0] if len(near) == 1 else None
        found[name] = same
    return found


# Operations on the canvas -----------------------------------------------------------------------------------
def _new_id(prefix, taken):
    while True:
        identity = prefix + secrets.token_hex(6)
        if identity not in taken:
            taken.add(identity)
            return identity


def _cards(document):
    cards = document.get('cards') or {}
    return dict(cards) if isinstance(cards, dict) else {c['id']: c for c in cards}


def _links(document):
    links = document.get('links') or {}
    return list(links.values()) if isinstance(links, dict) else list(links)


def script_settings(card):
    settings = (card.get('settings') or {}).get('script')
    return dict(settings) if isinstance(settings, dict) else {}


def script_sources(document, script):
    """The text cards linked into a script card, in the links' order; while there is one, the script is theirs."""
    cards, found = _cards(document), []
    for link in sorted(_links(document), key=lambda link: link.get('order') or 0):
        if (link.get('to') or {}).get('card') != script.get('id') or link.get('use') != 'prompt' or link.get('enabled') is False:
            continue
        source = cards.get((link.get('from') or {}).get('card'))
        if source is not None and source.get('type') in ('text', 'enhance') and source not in found:
            found.append(source)
    return found


def script_words(document, script):
    """What a script card is broken down from: the words of the text cards linked into it, else its own."""
    sources = script_sources(document, script)
    if not sources:
        return script.get('text') or ''
    return '\n\n'.join(words for words in ((source.get('text') or '').strip() for source in sources) if words)


def _made(prompt, shot):
    """What a breakdown wrote into the fields a person edits (description, lines, size), so a later breakdown can
    tell a row someone changed from one it may replace."""
    return digest(json.dumps([prompt or '', shot.get('framing') or '', shot.get('lines') or []], ensure_ascii=False,
                             sort_keys=True))


def edited(card):
    """Whether someone changed the description, lines or size of a row since the breakdown wrote it."""
    settings = card.get('settings') or {}
    shot = settings.get('shot')
    if not isinstance(shot, dict) or not shot.get('made'):
        return False
    return _made(settings.get('prompt'), shot) != shot['made']


def kept_on_breakdown(card):
    """A row a new breakdown keeps: generated (it has versions), locked, changed by hand, or not made by a breakdown
    at all (a shot card someone made or moved into the table has no breakdown mark)."""
    shot = (card.get('settings') or {}).get('shot')
    made_here = isinstance(shot, dict) and bool(shot.get('made'))
    return bool(card.get('versions')) or bool(card.get('locked')) or not made_here or edited(card)


def breakdown_counts(document, script_id):
    """(kept, replaced): the shot cards of this script's table a new breakdown keeps and those it replaces (any other
    card in the table's segment stays and is not counted)."""
    cards = _cards(document)
    script = cards.get(script_id) or {}
    segment = next((s for s in document.get('segments') or [] if s.get('id') == script_settings(script).get('segment')), None)
    rows = [cards[c] for c in (segment or {}).get('cards', []) if c in cards and cards[c].get('type') == 'shot']
    kept = sum(1 for card in rows if kept_on_breakdown(card))
    return kept, len(rows) - kept


def shot_settings(row, defaults):
    shot = {k: row[k] for k in ('framing', 'camera', 'sound') if row.get(k)}
    if row.get('lines'):
        shot['lines'] = deepcopy(row['lines'])
    shot['made'] = _made(row.get('action'), shot)
    settings = dict(prompt=row.get('action') or '', seconds=row.get('seconds') or DEFAULT_SECONDS, shot=shot)
    for name in ('aspect', 'quality'):
        if defaults.get(name):
            settings[name] = defaults[name]
    return settings


def _where_they_were(order, same, old_order, left, shots):
    """The new table with the kept cards no new row is (left) put back among its rows, each between the neighbours it had.

    order: the new rows; same: for each of them the card of the old table it is again, or None. The rows that are the same
    hold the places. The old shots between two of those and the new rows after the first of the two are one stretch worded
    anew: an old shot stands before the new row as far into it, so with one sentence changed the old shot is right before
    the new one. Another card (a note among the shots) stays after the shot it was behind."""
    row_of = {identity: number for number, identity in enumerate(same) if identity is not None}
    stretches = [(0, [])]      # (the new row it starts at, the old cards in it)
    for identity in old_order:
        if identity in row_of:
            stretches.append((row_of[identity] + 1, []))
        else:
            stretches[-1][1].append(identity)
    before = {}
    for first, old in stretches:
        new = next((n for n in range(first, len(same)) if same[n] is not None), len(same)) - first
        count, passed = sum(identity in shots for identity in old), 0
        for identity in old:
            if identity in left:
                before.setdefault(first + (passed * new // count if count else 0), []).append(('kept', identity, None))
            passed += identity in shots
    return [entry for number in range(len(order) + 1) for entry in [*before.get(number, []), *order[number:number + 1]]]


def _cast_card(identity, library, cast_cards):
    """A card of the canvas for a card of the library, its place still to be given (rect has its size alone)."""
    row = (cast_cards or {}).get(library)
    card = dict(id=identity, type='cast', ref='cast:' + library, z=0, **canvas_cast.look(row))
    card['rect'] = card_size(card)
    if (row or {}).get('name'):
        card['title'] = row['name']
    return card


def _taken(document):
    """Every id a new card or link must not take."""
    trash = document.get('trash') or {}
    return (set(_cards(document)) | set(trash if isinstance(trash, dict) else (t.get('id') for t in trash))
            | {link['id'] for link in _links(document)})


def unmet_names(document):
    """The people of the canvas's shots no library card was found for, in order of first use."""
    shots = ((card.get('settings') or {}).get('shot') for card in _cards(document).values() if card.get('type') == 'shot')
    return list(dict.fromkeys(name for shot in shots if isinstance(shot, dict) for name in shot.get('names') or []))


def people_of(row):
    """The people of a row, those who are only heard in it after the ones who are seen."""
    return [*(row.get('cast') or []), *(row.get('heard') or [])]


def _their_links(row, names, matches, cast_cards):
    """{library card: how it is linked} of these people of a shot: one who is seen with the pictures, one who is only heard (`heard`) for the
    voice alone, where the card has one."""
    heard = set(row.get('heard') or [])
    uses = {matches[name]: 'reference' for name in names if matches.get(name) and name not in heard}
    alone = [matches[name] for name in names if matches.get(name) and name in heard]
    rows = cast_cards or {}         # as the library lists them (agent/cast.row_view): `voice` says whether there is one
    return uses | {library: 'sound' for library in alone if library not in uses and (rows.get(library) or {}).get('voice')}


def _cast_link(identity, source, card, use, order):
    return dict(op='link', link={'id': identity, 'from': dict(card=source, port='out'), 'to': dict(card=card, port=use), 'use': use, 'order': order})


def parted(document, steps):
    """{name: library cards it was linked to by join_ops and taken back from}. `steps`: CanvasStore.taken_back."""
    out, cards = {}, _cards(document)
    for before, after in steps:
        made = {entry['id']: entry['value'] for entry in after if entry['area'] == 'cards' and isinstance(entry['value'], dict)}
        names = lambda entries: {name for entry in entries if entry['area'] == 'cards' and isinstance(entry['value'], dict)
                                 for name in ((entry['value'].get('settings') or {}).get('shot') or {}).get('names') or []}
        sources = {entry['value']['from']['card'] for entry in after if entry['area'] == 'links' and isinstance(entry['value'], dict)}
        refs = {str((made.get(source) or cards.get(source) or {}).get('ref') or '') for source in sources}
        for name in names(before) - names(after):
            out.setdefault(name, set()).update(ref[len('cast:'):] for ref in refs if ref.startswith('cast:'))
    return out


def join_ops(document, matches, cast_cards=None):
    """The operations that link the people of a table to the library cards found for them since it was made. `matches`: name ->
    library card. Every shot that waits for one of them gets its link, one changed by hand or generated too; nothing else of it
    changes but the note that the name has no card. A library card that is not on the canvas is put above its script."""
    cards, taken, links, ops = _cards(document), _taken(document), _links(document), []
    on_canvas = {c.get('ref'): identity for identity, c in cards.items() if c.get('type') == 'cast' and c.get('ref')}
    scripts = {identity: next((s for s in cards.values() if script_settings(s).get('segment') == segment.get('id')), None)
               for segment in document.get('segments') or [] for identity in segment.get('cards') or []}
    boxes = [card_box(card) for card in cards.values()]

    def put(library, shot):
        card = _cast_card(_new_id('k', taken), library, cast_cards)
        beside, size = scripts.get(shot['id']), card['rect']
        near = card_box(beside or shot)
        x, y = near['x'] + (near['w'] + MARGIN if beside else 0), near['y'] - size['h'] - GAP
        while over := [b for b in boxes if x < b['x'] + b['w'] and b['x'] < x + size['w'] and y < b['y'] + b['h'] and b['y'] < y + size['h']]:
            x = max(b['x'] + b['w'] for b in over) + GAP
        card['rect'] = dict(x=x, y=y, **size)
        boxes.append(card['rect'])
        ops.append(dict(op='add', card=card))
        return card['id']

    for identity, card in cards.items():
        settings = card.get('settings') or {}
        shot = settings.get('shot') if card.get('type') == 'shot' else None
        if not isinstance(shot, dict) or not any(matches.get(name) for name in shot.get('names') or []):
            continue
        mine = [link for link in links if (link.get('to') or {}).get('card') == identity and link.get('use') in ('reference', 'sound')]
        linked, order = {(link['from']['card'], link['use']) for link in mine}, max((link.get('order') or 0 for link in mine), default=-1) + 1
        for library, use in _their_links(shot, shot['names'], matches, cast_cards).items():
            if 'cast:' + library not in on_canvas:
                on_canvas['cast:' + library] = put(library, card)
            source = on_canvas['cast:' + library]
            if not {(source, 'reference'), (source, use)} & linked:
                ops.append(_cast_link(_new_id('l', taken), source, identity, use, order))
                order += 1
        left = [name for name in shot['names'] if not matches.get(name)]
        shot = {key: value for key, value in shot.items() if key != 'names'} | (dict(names=left) if left else {})
        ops.append(dict(op='update', id=identity, set=dict(settings=dict(settings, shot=shot))))
    return ops


def breakdown_ops(document, script_id, rows, matches, *, now, cast_cards=None, append=False, parts=None):
    """The operations that make the table: one atomic change, so one undo takes the whole breakdown back.

    matches: name -> cast card id or None (match_names). Rows of an earlier breakdown are removed (to the canvas's
    recently removed cards) unless kept_on_breakdown keeps them; a new row that is a kept row again is that card, not a
    copy, kept rows no new row matches stay where they were (_where_they_were), and the grid is laid out in table order.
    append=True (continuing after a part that did not finish) keeps every row and adds the new ones after them.
    A cast card already on the canvas is linked, not added again. cast_cards: optional cast id -> {'name'} for card
    titles. parts: (done, total) of a breakdown by the model, kept on the script card so it can be continued."""
    cards = _cards(document)
    script = cards.get(script_id)
    if script is None or script.get('type') != 'script':
        raise ValueError('not a script card')
    meta = script_settings(script)
    taken = _taken(document)
    segments = document.get('segments') or []
    ops, kept = [], []
    old = next((s for s in segments if s.get('id') == meta.get('segment')), None)
    if old is not None:
        for identity in old['cards']:
            card = cards.get(identity)
            if card is None:
                continue
            # Only shot cards a breakdown made and nobody kept go; a text or image card someone put in the
            # table's segment stays where it is.
            if append or card.get('type') != 'shot' or kept_on_breakdown(card):
                kept.append(identity)
            else:
                ops.append(dict(op='remove', id=identity))
        ops.append(dict(op='ungroup', segment=old['id']))
        segment_id = old['id']
    else:
        segment_id = _new_id('g', {s.get('id') for s in segments} | taken)

    box = card_box(script)   # where the page draws it (a stored width may be an older size)
    sx, sy, sw = box['x'], box['y'], box['w']
    left = sx + sw + MARGIN
    # Cast cards already on the canvas, by the library card they show.
    on_canvas = {c.get('ref'): identity for identity, c in cards.items() if c.get('type') == 'cast' and c.get('ref')}
    needed = list(dict.fromkeys(m for row in rows for m in _their_links(row, people_of(row), matches, cast_cards)))
    cast_card = {}
    placed = deep = 0      # how far right and down the ones put down here reach
    for library in needed:
        ref = 'cast:' + library
        if ref in on_canvas:
            cast_card[library] = on_canvas[ref]
            continue
        identity = _new_id('k', taken)
        cast_card[library] = identity
        card = _cast_card(identity, library, cast_cards)
        size = card['rect']
        card['rect'] = dict(x=left + placed, y=sy, **size)
        ops.append(dict(op='add', card=card))
        placed, deep = placed + size['w'] + GAP, max(deep, size['h'])
    top = sy + (max(deep, card_size(dict(type='cast'))['h']) + GAP * 2 if needed else 0)

    # A new row that is a kept shot again (the breakdown wrote the same description, size and lines for it, or the same
    # lines word for word) is that kept card, in the new row's place: a breakdown run again does not copy what it kept.
    # Kept cards no new row matches go back between their old neighbours.
    def lines_key(lines):
        return tuple((l.get('who', ''), l.get('line', '')) for l in lines or [] if isinstance(l, dict)) or None

    by_made, by_lines = {}, {}
    if not append:
        for identity in kept:
            card = cards[identity]
            shot = (card.get('settings') or {}).get('shot') or {} if card.get('type') == 'shot' else {}
            if shot.get('made'):
                by_made.setdefault(shot['made'], identity)
            if lines_key(shot.get('lines')):
                by_lines.setdefault(lines_key(shot.get('lines')), identity)
    used, order = set(), []
    for row in rows:
        settings = shot_settings(row, meta)
        again = by_made.get(settings['shot']['made'])
        if again is None or again in used:
            again = by_lines.get(lines_key(row.get('lines')))
        if again is not None and again not in used:
            used.add(again)
            order.append(('kept', again, None))
        else:
            order.append(('new', None, (row, settings)))
    # Which row of the old table each new row is again: a kept card, or a replaced one with the same words.
    old_order = [identity for identity in (old or {}).get('cards') or [] if identity in cards]
    if append:
        order = [('kept', identity, None) for identity in kept] + order
    else:
        replaced = {identity: (cards[identity].get('settings') or {}).get('shot') or {} for identity in old_order if identity not in kept}
        same = []
        for kind, identity, made in order:
            if kind == 'new':
                row, settings = made
                words, lines = settings['shot']['made'], lines_key(row.get('lines'))
                identity = next((i for i, shot in replaced.items() if shot.get('made') == words), None) or next(
                    (i for i, shot in replaced.items() if lines and lines_key(shot.get('lines')) == lines), None)
                replaced.pop(identity, None)
            same.append(identity)
        order = _where_they_were(order, same, old_order, [i for i in kept if i not in used],
                                 {i for i in old_order if cards[i].get('type') == 'shot'})
    # The grid's cell is the largest shot of the table as the page draws it (in its frame), so no two touch and cards
    # of one frame stand exactly GAP apart.
    sizes = [card_size(cards[identity]) if kind == 'kept' else card_size(dict(type='shot', settings=made[1]))
             for kind, identity, made in order if kind == 'new' or cards[identity].get('type') == 'shot']
    cell = dict(w=max((size['w'] for size in sizes), default=CARD_SIZE['w']),
                h=max((size['h'] for size in sizes), default=CARD_SIZE['h']))

    def place(slot, size):
        return dict(x=left + (slot % COLUMNS) * (cell['w'] + GAP), y=top + (slot // COLUMNS) * (cell['h'] + GAP), **size)

    # Every shot card of the table takes its place in the grid in the table's order, so the canvas has no holes where
    # replaced rows were (a card of another kind keeps its place).
    slot, final = 0, []
    for kind, identity, made in order:
        if kind == 'kept':
            card = cards[identity]
            if card.get('type') == 'shot':
                if card.get('rect') != place(slot, card_size(card)):
                    ops.append(dict(op='update', id=identity, set=dict(rect=place(slot, card_size(card)))))
                slot += 1
            final.append(identity)
            continue
        row, settings = made
        identity = _new_id('s', taken)
        unknown = [n for n in people_of(row) if not matches.get(n)]
        if unknown:
            settings['shot']['names'] = unknown
        if row.get('heard'):
            settings['shot']['heard'] = list(row['heard'])
        if row.get('place'):
            settings['shot']['place'] = dict(row['place'])
        ops.append(dict(op='add', card=new_card(dict(id=identity, type='shot', z=0, settings=settings,
                                                     rect=place(slot, card_size(dict(type='shot', settings=settings)))))))
        slot += 1
        for link_order, (library, use) in enumerate(_their_links(row, people_of(row), matches, cast_cards).items()):
            ops.append(_cast_link(_new_id('l', taken), cast_card[library], identity, use, link_order))
        final.append(identity)
    group = dict(id=segment_id, title=(old or {}).get('title'), cards=final)
    if (old or {}).get('production') is not None:
        group['production'] = old['production']
    ops.append(dict(op='group', segment=group))
    if not meta.get('segment'):
        meta.setdefault('size', dict(w=box['w'], h=box['h']))     # the shots stand beside it as it is drawn now
    meta.update(segment=segment_id, broken_at=now, source=digest(script_words(document, script)))
    if parts is not None:
        meta.update(parts_done=parts[0], parts_total=parts[1])
    else:
        meta.pop('parts_done', None)
        meta.pop('parts_total', None)
    ops.append(dict(op='update', id=script_id, set=dict(settings=dict(script.get('settings') or {}, script=meta))))
    return ops


def table_names(document, script_id):
    """The names the rows of this script's table already use (speakers and cast not yet in the library)."""
    cards = _cards(document)
    segment = next((s for s in document.get('segments') or []
                    if s.get('id') == script_settings(cards.get(script_id) or {}).get('segment')), None)
    names = []
    for identity in (segment or {}).get('cards', []):
        shot = ((cards.get(identity) or {}).get('settings') or {}).get('shot') or {}
        names += [line.get('who') for line in shot.get('lines') or [] if isinstance(line, dict)] + list(shot.get('names') or [])
    titles = {c.get('id'): c.get('title') for c in cards.values() if c.get('type') == 'cast'}
    for link in _links(document):
        if link.get('to', {}).get('card') in (segment or {}).get('cards', []) and titles.get(link.get('from', {}).get('card')):
            names.append(titles[link['from']['card']])
    return [n for n in dict.fromkeys(names) if n]


# Episodes ---------------------------------------------------------------------------------------------------
EPISODE = re.compile(r'^(.*?)(\d+)$')


def next_episode(episode, taken=()):
    """'e01' -> 'e02', 'ep9' -> 'ep10', None -> 'e02' (a canvas without an episode is the first). Skips taken ones."""
    match = EPISODE.match(episode or '')
    prefix, number, width = (match[1], int(match[2]), len(match[2])) if match else ('e', 1, 2)
    while True:
        number += 1
        candidate = '%s%0*d' % (prefix, width, number)
        if candidate not in taken:
            return candidate


def episode_document(document):
    """The next episode's canvas: the cast, settings and prop cards where they were, and each script card with
    its style, size and quality but no text, segment or breakdown. No shots, links, segments or trash."""
    cards = []
    for card in _cards(document).values():
        if card.get('type') == 'cast':
            cards.append({k: deepcopy(card[k]) for k in ('id', 'type', 'rect', 'z', 'title', 'ref') if k in card}
                         | dict(locked=False, current=None, versions=[]))
        elif card.get('type') == 'script':
            meta = {k: v for k, v in script_settings(card).items() if k in ('style', 'aspect', 'quality')}
            settings = dict(script=meta) if meta else None
            kept = {k: deepcopy(card[k]) for k in ('id', 'type', 'rect', 'z') if k in card}
            cards.append(kept | dict(text='', locked=False, current=None, versions=[], **({'settings': settings} if settings else {})))
    return dict(schema_version=document.get('schema_version', 1), cards=cards, links=[], segments=[])


# What a shot card of a table asks the model ---------------------------------------------------------------------
VOICE_OVER = 'A voice'   # who says a line the table gives no speaker for (the prompt is written in English)


def script_of(document, card_id):
    """The script card whose table holds this shot card, or None."""
    segments = {s.get('id'): s for s in document.get('segments') or []}
    for card in _cards(document).values():
        if card.get('type') == 'script':
            segment = segments.get(script_settings(card).get('segment'))
            if segment is not None and card_id in segment.get('cards', []):
                return card
    return None


def shot_request(document, card_id, cast_views, words=None):
    """(play, shot) for drama.prompt from a shot card with settings.shot, or None for any other card.

    cast_views: the cast library cards linked into this card ({name, description, kind, shown, heard}: whether its
    pictures and its recording go along), in link order. The play's
    style is the table's script card's; its characters are the linked cards and every speaker of a line, so a
    line by someone without a card still reads as a line. The card's prompt is the shot's action, or `words`: those
    of the text or enhance card linked in for it, which are what the card's box shows then."""
    card = _cards(document).get(card_id)
    settings = (card or {}).get('settings') or {}
    fields = settings.get('shot')
    if not isinstance(fields, dict):
        return None
    characters, names, carried, others = {}, {}, {}, []
    for view in cast_views or []:
        name = _text((view or {}).get('name'))
        if not name or name in characters:
            continue
        characters[name] = dict(name=name, **({'look': _text(view['description'])} if view.get('description') else {}))
        others.append(dict(handle=name, also=view.get('also')))
        names[_plain(name)], carried[name] = name, {key: view[key] for key in ('kind', 'shown', 'heard') if key in view}
    from .agent.cast_mention import other_handles
    for called, name in other_handles(others).items():
        names.setdefault(_plain(called), name)
    lines = []
    for line in fields.get('lines') or []:
        if not isinstance(line, dict) or not _text(line.get('line')):
            continue
        who = _text(line.get('who')) or VOICE_OVER
        key = names.get(_plain(who), who)
        characters.setdefault(key, dict(name=key))
        how = _text(line.get('how'))
        if _said_over(dict(line, who=who)):
            closed = _silent([dict(line, who=who)], _text(settings.get('prompt') if words is None else words))
            if closed or not layout.besides_voice(how):
                how = prompts.OVER_THE_PICTURE + (prompts.ITS_LIPS_CLOSED if closed else '')
        lines.append(dict(who=key, line=_text(line['line']), **({'how': how} if how else {})))
    action = _text(settings.get('prompt') if words is None else words)
    parts = _in_parts(action, fields.get('place'))
    if len(parts) > 1:
        # A picture of the place says what it looks like: the words do not say it as well.
        from .prompt_english import english
        seen = any(view.get('kind') == 'setting' and view.get('shown') for view in carried.values())
        head, rest = (english(part.strip()).strip() for part in (parts[1] if seen else parts[0], parts[2]))
        action = head + (' ' if head and rest and head[-1] != '。' else '') + rest
    shot = dict(action=action, lines=lines, cast=[k for k in characters if k != VOICE_OVER])
    for name in ('framing', 'camera', 'sound'):
        if _text(fields.get(name)):
            shot[name] = framing(fields[name]) if name == 'framing' else _text(fields[name])
    if isinstance(settings.get('seconds'), (int, float)) and not isinstance(settings['seconds'], bool):
        shot['seconds'] = settings['seconds']
    play = dict(characters=characters, shots=[shot])
    style = script_settings(script_of(document, card_id) or {}).get('style')
    if style:
        play['style'] = _text(style)
    play, shot = in_english(play, shot)
    # What the pictures and the recording sent along already show is not told as well: words on it stand against them.
    from .reference_words import told
    for name, view in carried.items():
        person = play['characters'][name]
        if person.get('look'):
            person['look'] = told(person['look'], **dict(dict(shown=False), **view))
    return play, shot


def in_english(play, shot):
    """The play and shot with what the prompt says in English where it is known (prompt_english.in_english)."""
    from .prompt_english import in_english as english_play
    play, shot = english_play(play, shot)
    play['shots'] = [shot]
    return play, shot


def shot_prompt(document, card_id, cast_views, words=None):
    """The model prompt of a table's shot card (drama.prompt, as an Autopilot film writes it), or None. '' where nothing
    says what happens in it: a size and a camera alone are no video. A description that is a whole prompt already (its
    parts have names, as an enhance card writes them) is not put into another: it gets what the table says besides."""
    request = shot_request(document, card_id, cast_views, words)
    if request is None:
        return None
    play, shot = request
    return _worded(play, shot) if shot['action'] or shot['lines'] else ''


def _worded(play, shot):
    from .agent import drama
    from .canvas_words import SEEN_PART, with_shared
    if not SEEN_PART.search(shot['action']):
        return drama.prompt(play, shot)
    whole = with_shared(shot['action'], [_besides(play, shot)])
    sound = (shot.get('sound') or '').rstrip('. ')
    return re.sub(r'(?m)^([ \t]*overall_soundscape[ \t]*:)(?:[ \t]*N/A\b\.?)?', lambda found: found[1] + ' ' + sound + '.', whole, count=1) if sound else whole


def _besides(play, shot):
    """What the table says besides its description, in the words of the prompt: its look, size, people, camera and lines."""
    from .agent import drama
    seen = drama.prompt(play, dict(shot, action='')).split('\n\noverall_soundscape:')[0]
    return seen.removeprefix('integrated_multimodal_description: ').removeprefix('[Shot 1]').strip()


def shot_besides(document, card_id, cast_views):
    """That of a table's shot card; '' for any other."""
    request = shot_request(document, card_id, cast_views, '')
    return _besides(*request) if request else ''


def shot_undescribed(document, card_id, cast_views):
    """The model prompt of a table's shot card with nothing said of what happens in it: its look, size, people and camera."""
    from .agent import drama
    return drama.prompt(*shot_request(document, card_id, cast_views, ''))


def shot_frame(document, card_id, cast_views, rows, names):
    """What a job keeps of a table's shot card whose description is still to be written, for finished_shot; None where that is too
    much to keep. `rows`: the reference rows whose people are said in front (cast_mention.script_cast), or None; `names`: the
    people a description may call by "@", which a script does not."""
    from .canvas_words import FRAME_BYTES, size
    request = shot_request(document, card_id, cast_views, '')
    if request is None:
        return None
    play, shot = request
    kept = dict(play={key: value for key, value in play.items() if key != 'shots'}, shot=shot, names=list(names),
                **({'rows': [dict(row, cast={key: row['cast'][key] for key in ('id', 'name', 'also', 'setting', 'prop') if key in row['cast']})
                             if row.get('cast') else row for row in rows]} if rows else {}))
    if size(kept) > FRAME_BYTES:    # without what the people look like, which can be long: the pictures say it
        plain = {who: {key: value for key, value in person.items() if key != 'look'} for who, person in play['characters'].items()}
        kept['play'] = dict(kept['play'], characters=plain)
    return kept if size(kept) <= FRAME_BYTES else None


def finished_shot(text, kept, shared=''):
    """The prompt of that shot once `text`, its description, is written; the `shared` words name the same people."""
    from .agent import cast_mention
    from .canvas_words import with_shared
    shot = dict(kept['shot'], action=cast_mention.unmarked(text, kept['names']).strip())
    prompt = with_shared(_worded(dict(kept['play'], shots=[shot]), shot), [shared])
    return cast_mention.script_cast(prompt, kept['rows']) if kept.get('rows') else prompt
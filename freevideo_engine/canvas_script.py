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
                settings.shot.names until a card is made for them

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

from . import canvas_script_prompt as prompts
from .canvas_script_prompt import (SPEAKING, SPEAKING_HOW, SPEAKING_TO, SPEAKING_TO_AFTER, SPEAKING_TO_HOW, SPEAKING_TWO,
                                    SPEAKING_VOICE)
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
NAME_SPLIT = re.compile(r'[、,，/;；|\s]+')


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
    for name in NAME_SPLIT.split(_text(value)):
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
# Words before a colon that label a field of the script, not a speaker.
NOT_SPEAKERS = {_w.casefold() for _w in ('时间', '地点', '人物', '场景', '画面', '备注', '注', '景别', '镜头', '字幕', '道具', '服装',
                                         '音效', '音乐', '剧本', '标题', '集', '第', 'time', 'place', 'note', 'scene', 'title',
                                         'location', 'cast', 'sound', 'music', 'title card', 'on screen', 'angle on', 'close on')}
# Of those, the fields that name something to see; the others (the time, the place, a note, music) are no shot by themselves.
SEEN_FIELDS = {'画面', '镜头', '字幕', '道具', '服装', 'title card', 'on screen', 'angle on', 'close on'}
# A line of its own that says how the script goes on, or heads a list: nothing to see in it.
CUES = re.compile(r'(?:全?剧终|全?文?完|本[集场]完|(?:未完)?待续|淡入|淡出|切至|切到|切回|转场|闪回(?:结束)?|人物表|人物小传|人物介绍|出场人物'
                  r'|fade (?:in|out)|(?:smash |match |jump )?cut to|dissolve to|(?:the )?end|characters)', re.I)
TITLE_CHARS = 20        # a first line up to this long, without a stop and right before a scene heading, is the title
# Speakers who are not someone on screen: their lines are kept, but they are not cast.
VOICES = {_w.casefold() for _w in ('画外音', '旁白', '内心独白', '独白', '广播', '电话', 'os', 'vo', 'v.o.', 'o.s.', 'narrator',
                                   'voice over', 'voice-over')}
INTRO = re.compile(r'([^\s，。！？、（(]{1,12})[（(]([^）)]{6,200})[）)]')
ACTION_CHARS = 160      # an action paragraph longer than this is cut into beats at sentences


def parse_beats(text):
    """The script as beats in order: {'kind': 'scene'|'action'|'line', 'text', 'who'?, 'how'?}. A scene heading (or
    the title) is context for the shots after it; an action paragraph is one beat, cut at sentences when long; a
    line of dialogue keeps the speaker's name and its words exactly as written."""
    beats = []
    for raw in (text or '').replace('\r\n', '\n').split('\n'):
        line = raw.strip()
        if not line:
            continue
        # A heading may be set in bold: **第一场 清晨 海边**
        if SCENE.match(line.lstrip('*_ ')) or line.startswith(('《', '<<')):
            beats.append(dict(kind='scene', text=line))
            continue
        match = LINE.match(line)
        if match and _name(match[1]).casefold() not in NOT_SPEAKERS and not CUES.fullmatch(_name(match[1])) and match[4].strip():
            beat = dict(kind='line', who=_name(match[1]), text=match[4].strip().strip('“”"「」'))
            how = match[2] or match[3]
            if how:
                beat['how'] = how.strip()
            beats.append(beat)
            continue
        for piece in (_pieces(line, ACTION_CHARS, SENTENCE) if len(line) > ACTION_CHARS else [line]):
            if piece.strip():
                beats.append(dict(kind='action', text=piece.strip()))
    first = beats[0] if len(beats) > 1 and beats[1]['kind'] == 'scene' else None
    if first and first['kind'] == 'action' and len(first['text']) <= TITLE_CHARS and first['text'][-1] not in STOPS:
        first['title'] = True
    return beats


def speakers(beats):
    return list(dict.fromkeys(b['who'] for b in beats if b['kind'] == 'line'))


def is_voice(name):
    return (name or '').strip().casefold() in VOICES


def looks(beats, names):
    """What the script says a person looks like where they first appear: 许晴（二十六岁，短发……） -> that text."""
    found = {}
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
        if merged and all(b['kind'] == 'scene' for b in merged[-1]):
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
SHOT_LINES = 2          # spoken lines in one shot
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
    """The lines of one question as shots. An action is a shot. A line someone says joins the shot before it when the
    model has them in one shot: at most SHOT_LINES of them, and never over a scene heading."""
    heard = [dict(who=b['who'], line=b['text']) for b in part if b['kind'] == 'line']
    names = {*names, *speakers(part)}
    shots = []
    for index, beat in enumerate(beats):
        if beat['kind'] == 'scene' or _only_a_note(beat):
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
        if line and row.get('same') and before and before['beats'][-1] == index and before['said'] < SHOT_LINES:
            before['beats'].append(index + 1)
            before['said'] += 1
            before['action'] = _then(before['action'], text) if text else before['action']
            continue
        shots.append(dict(beats=[index + 1], said=int(line), framing=row.get('framing') or 'Medium shot', action=text, camera=row.get('camera', '')))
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
    return bool(match) and match[1].casefold() in NOT_SPEAKERS - SEEN_FIELDS


def _only_a_note(beat):
    """Whether an action beat shows nothing: a field of the script (时间：清晨, 备注：……, 时间： with nothing after it), the
    title, a rule (---), or a cue (淡出, CUT TO:, （完）)."""
    if beat['kind'] != 'action':
        return False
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
    one-character name (林) is part of too many words (树林) and counts only as the speaker of a line."""
    return len(name) >= 2 and name in text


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
    people = [w for w in dict.fromkeys(l['who'] for l in lines) if w and not is_voice(w)]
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


def _toward(lines, beats, numbers, names):
    """Whom the shot's first speaker speaks to: a known name the line calls, else whoever speaks next to it in the
    same scene (the line before, then the line after)."""
    if not lines or is_voice(lines[0]['who']):
        return None
    who = lines[0]['who']
    for name in names:
        if name != who and not is_voice(name) and _named(name, lines[0]['line']):
            return name
    first, last = min(numbers), max(numbers)
    for around in (reversed(beats[:first - 1]), beats[last:]):
        for beat in around:
            if beat['kind'] == 'scene':
                break
            if beat['kind'] == 'line' and beat['who'] != who and not is_voice(beat['who']):
                return beat['who']
    return None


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


def _spoken_seconds(line):
    """How long a line takes to say: about four Chinese characters a second, its stops counted as pauses, or two and a
    half words."""
    if CJK_TEXT.search(line):
        return len(line) / 4
    return len(line.split()) / 2.5


def _shot_seconds(given, lines, actions, description, size):
    """The length of a shot the model gave none for, from the script: the lines read aloud and a second to react;
    a shot without lines a second and a half for each thing it shows (a clause of the script's action, else of the
    description), three to six seconds, a second more for a wide shot that sets the place."""
    spoken = sum(_spoken_seconds(l['line']) for l in lines)
    if given:
        return max(given, _half(spoken))
    clauses = len([c for c in CLAUSES.split(actions or description) if c.strip()])
    shown = min(max(1.5 * clauses, 3), 6) + (1 if size in WIDE and not lines else 0)
    if lines:
        return _half(max(spoken + 1, MIN_SHOT_SECONDS, shown if actions else 0))
    return _half(shown)


def _half(seconds):
    """To the half second above."""
    return math.ceil(seconds * 2) / 2


def _size(given, lines, cast, opening):
    """The shot size. Measured on the local model: it answers a medium shot for most shots whatever they show (27 of
    36 on the test episode), and asked to choose by what the shot shows it groups the lines worse. So a medium shot
    is read as no choice and the size follows what the shot shows: someone speaking a medium close-up, the first shot
    of a scene a full shot that sets the place, a shot with no one in it a close-up of the thing it shows. Any other
    size the model answered stays."""
    if given != 'Medium shot':
        return given
    if any(not is_voice(l['who']) for l in lines):
        return 'Medium close-up'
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
    """What a shot shows with its scene's time and place before it, each only when the words do not have it yet."""
    time, place = scene_place(heading or '', names)

    def written(words):         # whole words where a language has them: "birthday" does not say it is day
        edge = '' if CJK_TEXT.search(words) else r'\b'
        return bool(re.search(edge + re.escape(words) + edge, action, re.I))
    place = '' if place and written(place) else place
    time = '' if time and written('夜' if time == '夜晚' else time) else time
    where = [word for word in (time, place) if word]
    if not where:
        return action
    chinese = bool(CJK_TEXT.search(where[0]))
    words = prompts.PLACE_COMMA[chinese].join(where if chinese else where[::-1])
    return prompts.PLACED[chinese] % (words[0].upper() + words[1:]) + action


def rows_from_shots(shots, beats, names, scene=None):
    """The model's shots -> table rows: the lines are the beats' own words; the cast are the speakers and the known
    names in the shot's beats. scene: the heading of the scene the beats begin in, when it is not among them."""
    rows = []
    heard = [dict(who=b['who'], line=b['text']) for b in beats if b['kind'] == 'line']
    for shot, numbers in zip(shots, _with_every_beat(shots, beats)):
        covered = [beats[n - 1] for n in numbers]
        lines = [dict(who=b['who'], line=b['text'], **({'how': b['how']} if b.get('how') else {})) for b in covered if b['kind'] == 'line']
        text = ' '.join(b['text'] for b in covered if b['kind'] == 'action') + ' ' + shot.get('action', '')
        action = describe(shot.get('action'), covered, lines, heard, _toward(lines, beats, numbers, names))
        # Everyone the description names is in the shot: a reference picture goes only to the cast.
        cast = [l['who'] for l in lines if not is_voice(l['who'])]
        cast += [name for name in names if not is_voice(name) and (_named(name, text) or _named(name, action))]
        first = min(numbers)
        opening = first == 1 or beats[first - 2]['kind'] == 'scene'
        size = _size(framing(shot.get('framing', '')), lines, cast, opening)
        actions = ' '.join(b['text'] for b in covered if b['kind'] == 'action')
        seconds = _shot_seconds(seconds_of(shot.get('seconds')), lines, actions, action, size)
        heading = next((b['text'] for b in reversed(beats[:first]) if b['kind'] == 'scene' and SCENE.match(b['text'].lstrip('*_ '))), scene)
        rows.append(dict(framing=size, action=_placed(action, heading, names), lines=lines,
                         seconds=seconds_of(max(seconds, MIN_SHOT_SECONDS)), cast=list(dict.fromkeys(cast)),
                         camera=_text(shot.get('camera')), sound=''))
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
    names = list(dict.fromkeys([*met, *speakers(beats)]))
    people = {name: dict(look=look) for name, look in looks(beats, names).items()}
    parts = split_beats(beats, limit)
    rows, scene = [], None
    for index, part in enumerate(parts):
        before = scene              # the scene this part begins in
        scene = next((b['text'] for b in reversed(part) if b['kind'] == 'scene' and SCENE.match(b['text'].lstrip('*_ '))), scene)
        if index < skip:
            continue
        if stop is not None and stop():
            return rows, people, _problem('stopped')
        if not any(b['kind'] != 'scene' for b in part):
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


def prompt_texts(rows, people=None, names=()):
    """What a breakdown wrote that goes into a shot's prompt and is not English yet: descriptions, camera moves, how a
    line is said, the names and the people's looks."""
    from .prompt_english import needs
    texts = list(names)
    for row in rows:
        texts += [row.get('action') or '', row.get('camera') or '']
        texts += [line.get('how') or '' for line in row.get('lines') or []]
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
def match_names(names, cast_rows):
    """Each name -> the id of the cast card it is, or None. Same name first (case, width, spaces and punctuation
    ignored), then the one card whose name contains it or is contained in it (two characters or more). Characters
    are preferred over settings and props of the same name."""
    order = {'character': 0, 'setting': 1, 'prop': 2}
    cards = sorted((r for r in cast_rows if isinstance(r, dict) and r.get('id') and r.get('name')),
                   key=lambda r: order.get(r.get('kind'), 3))
    plain = [(_plain(r['name']), r['id']) for r in cards]
    found = {}
    for name in names:
        word = _plain(name)
        same = next((identity for card, identity in plain if word and card == word), None)
        if same is None and len(word) >= 2:
            near = list(dict.fromkeys(identity for card, identity in plain if len(card) >= 2 and (word in card or card in word)))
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
    taken = set(cards) | set((document.get('trash') or {}) if isinstance(document.get('trash'), dict)
                             else (t.get('id') for t in document.get('trash') or []))
    taken |= {l['id'] for l in _links(document)}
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
    needed = list(dict.fromkeys(m for row in rows for m in (matches.get(n) for n in row.get('cast') or []) if m))
    cast_card = {}
    placed = deep = 0      # how far right and down the ones put down here reach
    for library in needed:
        ref = 'cast:' + library
        if ref in on_canvas:
            cast_card[library] = on_canvas[ref]
            continue
        identity = _new_id('k', taken)
        cast_card[library] = identity
        card = dict(id=identity, type='cast', ref=ref, z=0, **canvas_cast.look((cast_cards or {}).get(library)))
        size = card_size(card)
        card['rect'] = dict(x=left + placed, y=sy, **size)
        title = ((cast_cards or {}).get(library) or {}).get('name')
        if title:
            card['title'] = title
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
        unknown = [n for n in row.get('cast') or [] if not matches.get(n)]
        if unknown:
            settings['shot']['names'] = unknown
        ops.append(dict(op='add', card=new_card(dict(id=identity, type='shot', z=0, settings=settings,
                                                     rect=place(slot, card_size(dict(type='shot', settings=settings)))))))
        slot += 1
        for link_order, library in enumerate(dict.fromkeys(matches.get(n) for n in row.get('cast') or [] if matches.get(n))):
            ops.append(dict(op='link', link={'id': _new_id('l', taken), 'from': dict(card=cast_card[library], port='out'),
                                             'to': dict(card=identity, port='reference'), 'use': 'reference', 'order': link_order}))
        final.append(identity)
    group = dict(id=segment_id, title=(old or {}).get('title'), cards=final)
    if (old or {}).get('production') is not None:
        group['production'] = old['production']
    ops.append(dict(op='group', segment=group))
    meta.update(segment=segment_id, broken_at=now, source=digest(script.get('text') or ''))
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
    characters, names, carried = {}, {}, {}
    for view in cast_views or []:
        name = _text((view or {}).get('name'))
        if not name or name in characters:
            continue
        characters[name] = dict(name=name, **({'look': _text(view['description'])} if view.get('description') else {}))
        names[_plain(name)], carried[name] = name, {key: view[key] for key in ('kind', 'shown', 'heard') if key in view}
    lines = []
    for line in fields.get('lines') or []:
        if not isinstance(line, dict) or not _text(line.get('line')):
            continue
        who = _text(line.get('who')) or VOICE_OVER
        key = names.get(_plain(who), who)
        characters.setdefault(key, dict(name=key))
        lines.append(dict(who=key, line=_text(line['line']), **({'how': _text(line['how'])} if line.get('how') else {})))
    shot = dict(action=_text(settings.get('prompt') if words is None else words), lines=lines, cast=[k for k in characters if k != VOICE_OVER])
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
                **({'rows': [dict(row, cast={key: row['cast'][key] for key in ('id', 'name', 'setting', 'prop') if key in row['cast']})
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
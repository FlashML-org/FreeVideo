"""What the lines around the drama of a script are: the lists before it (people, places, props), the headings of its shots and the
scene headings written without a number, and who is only heard. canvas_script.parse_beats asks line by line; nothing here knows of
the beats before. Every form here was read as a shot, or said aloud by somebody called "Shot 1", before.
"""
from __future__ import annotations

import re

from . import canvas_script_prompt as prompts

NUMBER = r'[0-9０-９一二三四五六七八九十百零〇两]{1,4}'
MARKS = '*_#【】[]［］ \t'               # what a heading is set in: **人物表**, 【人物】, # 角色
BULLET = re.compile(r'^(?:[-*•·◆●▪]|[0-9]{1,2}\s?[.、）)])\s*')

# A line of its own that heads a list, by what the list is of.
LISTS = {
    'people': ('角色', '人物', '人物表', '角色表', '人物介绍', '角色介绍', '人物小传', '人物设定', '角色设定', '出场人物', '登场人物', '主要人物', '主要角色',
               'characters', 'cast', 'cast of characters', 'main characters'),
    'places': ('场景', '场景表', '场景设定', '场景列表', '主要场景', 'locations', 'settings', 'scenes'),
    'other': ('产品', '道具', '道具表', '服装', '服装表', 'props', 'costumes')}
_LISTS = {word: of for of, words in LISTS.items() for word in words}
_SIMPLE = str.maketrans('場內臺鏡頭畫絡紹設', '场内台镜头画络绍设')


def list_heading(line):
    """'people', 'places' or 'other' for a line that only heads such a list, else None."""
    return _LISTS.get(line.strip(MARKS).rstrip('：: ').strip(MARKS).casefold().translate(_SIMPLE))


_PERSON = re.compile(r'^([^：:（(，,。！？!?]{1,24}?)\s*(?:[（(]([^）)]{1,80})[）)])?\s*(?:[：:，,]|\s[-–—]\s|$)\s*(.*)$')
# What somebody is like, not what somebody says: 男，62岁……, 女 23 岁, aged 62.
_LOOKS = re.compile(r'^(?:男|女)(?:性|孩)?(?=[，,、/\s])(?=.{0,12}[0-9０-９一二三四五六七八九十]{1,3}\s?(?:多)?岁)|^(?:约|大约)?[0-9０-９]{1,3}\s?岁'
                    r'|^(?:male|female|man|woman|boy|girl)\b.{0,20}\b[0-9]{1,2}\b|^aged? [0-9]{1,2}\b', re.I)


def person(line):
    """(name, what the line says of them) of a line of the people's list."""
    line = BULLET.sub('', ' '.join(line.strip(MARKS).split()))      # runs of spaces took seconds to look through
    name, _, looks = line.partition(' ')
    if _LOOKS.match(looks) and not re.search('[：:（(，,。！？!?]', name):
        return name, looks.rstrip('。. ')       # 林夏 28岁 护士 短发: nothing but spaces between them
    match = _PERSON.match(line)
    if not match or not match[1].strip():
        return None
    said = '，'.join(filter(None, (match[2], match[3].strip())))
    return match[1].strip(), said.rstrip('。. ')


def is_person(line):
    """Whether a line is one of a people's list even where no heading says so: it begins with sex or age after the name."""
    found = person(line)
    return bool(found and _LOOKS.match(found[1]))


def drama_begins(line, people, of):
    """Whether a line right under a list, with no empty line between, is no more of it but what happens: 李雷走进教室。 people: whom the
    list has named so far. 苏晴母亲，退休教师 and 李雷的妈妈 are still of it."""
    line = line.strip(MARKS)
    if re.search('[：:（(]', line) or is_person(line):
        return False
    stops = line[-1:] in '。！？!?…'
    if of == 'people' and stops and not person(line):
        return True
    after = next((line[len(name):] for name in sorted(people, key=len, reverse=True) if len(name) > 1 and line.startswith(name)), '')
    return bool(after) and after[0] not in '，,、 \t-–—的' and (stops or len(after) > 2 and not re.search('[，,、]', after))


_PLACE = re.compile(r'^(?:[场場]景\s?)?(?:([A-Za-z]|%s)(?=[\s、.．:：)）])[\s、.．:：)）]{1,3})?([^：:，,。（(]{1,24})(?:[：:，,（(。](.*))?$' % NUMBER)


def place(line):
    """((label, name), (time, name)) of a line of the places' list: A 家具店门口：玻璃大门，门外台阶，白天。"""
    match = _PLACE.match(line.strip(MARKS).lstrip('-•· '))
    name = match and match[2].strip()
    if not name:
        return None
    return (match[1] or '').upper(), name, time_in(match[3] or '')


PLACE_LOOKS = 30        # letters of a place's description that go with every shot there: whole sentences from its beginning


def place_looks(line):
    """What a line of the places' list says the place looks like, without the time of day: 玻璃大门，门外台阶."""
    match = _PLACE.match(line.strip(MARKS).lstrip('-•· '))
    said = (match and match[3] or '').strip()
    chinese = bool(re.search('[\u3400-\u9fff]', said))
    comma, most = ('，', PLACE_LOOKS) if chinese else (', ', 3 * PLACE_LOOKS)
    sentences = [[words for words in (clause.strip(' ）)') for clause in re.split('[，,、]', sentence))
                  if words and words not in prompts.CHINESE_TIMES and words not in prompts.CHINESE_SIDES]
                 for sentence in re.split(r'[。！？!?；;]|\.(?=\s|$)', said)]
    # A first sentence that is too long by itself is kept up to a comma.
    for parts in ([comma.join(sentence) for sentence in sentences if sentence], sentences[0]):
        kept = ''
        for part in parts:
            if len(kept + part) > most:
                break
            kept = kept + comma + part if kept else part
        if kept:
            return kept
    return ''


def time_in(text):
    """The first word for a time of day that stands in a description, as a picture is told it; '' without one."""
    for word in re.split(r'[\s，,。；;、：:（）()]+', text):
        if word in prompts.CHINESE_TIMES:
            return prompts.CHINESE_TIMES[word]
    found = [(text.find(word), -len(word), word) for word in prompts.CHINESE_TIMES if len(word) > 1 and word in text]
    return prompts.CHINESE_TIMES[min(found)[2]] if found else ''


# Shot headings --------------------------------------------------------------------------------------------------
# 镜1（约12秒）场景A, 镜头 3：, 分镜2, 第3镜, 第三个镜头, 【镜头1】, Shot 4 (3s). Not 镜头2米外, nor "Shot 3 times".
SHOT = re.compile(r'^[*_#【\[（( \t]{0,6}(?:第\s?%s\s?(?:个|组)?\s?(?:分?[镜鏡][头頭]?)|分?[镜鏡][头頭]?\s?[号號]?\s?[#＃]?\s?%s(?:\s?[-–]\s?[0-9]{1,3})?)'
                  r'(?=$|[\s\]】）)（(：:，,、.．。/|*—–-])(.*)$'
                  r'|^[*_#【\[（( \t]{0,6}shot\s?#?\s?[0-9]{1,4}[a-z]?(?=\s*(?:$|[\]】）)（(：:/|.,*—–-]))(.*)$' % (NUMBER, NUMBER), re.I)
_CLOCK = re.compile(r'([0-9]{1,2}):([0-9]{2})(?:\.[0-9]+)?\s?[-–—~～至到]\s?([0-9]{1,2}):([0-9]{2})(?:\.[0-9]+)?')
_SECONDS = re.compile(r'(?:时长|時長|约|約|大约|共|duration|about)?\s?[：:]?\s?(?:约|約)?\s?(?:([0-9]+(?:\.[0-9]+)?)\s?(?:秒|s)?\s?[-–—~～至到]\s?)?([0-9]+(?:\.[0-9]+)?)\s?(?:秒[钟鐘]?|s(?:ec(?:ond)?s?)?)', re.I)
_WHERE = re.compile(r'[场場]景\s?[：:]?\s?([A-Za-z]|%s)(?![A-Za-z\u3400-\u9fff])' % NUMBER)
HEADS = 80          # how far into the line a heading gives its seconds and its place; what follows is the script's words
SIZED = re.compile(r'^((?:大|中)?特写|中?近景|中景|全景|大?[远遠]景)(?:\s*$|[\s，,、：:。/|]+)')


# What stands before a colon and is the camera's word, not a name: 特写, 接一个近景, 空镜, 镜头切到, 画面转向.
_SHOWN = re.compile(r'(?:镜头|鏡頭|画面|畫面)?(?:再|又|然后)?(?:接|切|转|轉|给|給|插入|来|推|拉|摇|移)?(?:切|转|轉|给|給)?(?:到|至|向|回|入|出|近)?(?:一?[个個组組])?'
                    r'(?:((?:大|中)?特写|特寫|中?近景|中景|大?全景|大?[远遠]景)|空[镜鏡]|[主客][观觀](?:视角)?|航拍|俯拍|仰拍|慢动作|慢[镜鏡]|定格)?(?:镜头|鏡頭|镜|头|頭|画面|畫面)?')
_SHOWN_WORD = re.compile(r'特[写寫]|[近中全远遠]景|[镜鏡]|画面|畫面|航拍|俯拍|仰拍|慢动作|定格|^(?:切|转|轉)(?:到|至|向|回)$')


def shown(name):
    """The size ('' when it gives none) of words before a colon that say how something is seen, None when they are somebody."""
    match = _SHOWN.fullmatch(name.strip()) if len(name) < 16 and _SHOWN_WORD.search(name.strip()) else None
    if match and '航拍' in name:
        return '远景'
    return None if match is None else (match[1] or '').replace('寫', '写').replace('遠', '远').lstrip('大中') or match[1] or ''


_PAST = re.compile(r'.{0,8}(?:前|后|後|日|天|年|月|夜|晚|晨|时|時|点|點)')


def bracketed_action(line):
    """What a line in brackets shows when it is a sentence and not the heading of a scene: 【电梯门开，助理带着四个人快步走出】. None for
    a heading (【三年前，沈家老宅】, 【客厅，夜】) and for a cue."""
    match = re.fullmatch(r'【([^】]{8,80})】', line.strip('*_ '))
    parts = [part.strip() for part in re.split('[，,。；;！!]', match[1]) if part.strip()] if match else []
    if len(parts) < 2 or max(map(len, parts)) < 6 or re.match('闪回|閃回|回忆|回憶|字幕|转场|轉場|音|第', parts[0]):
        return None
    if loose_heading(match[1]) or any(part in prompts.CHINESE_SIDES or part in prompts.CHINESE_TIMES or _PAST.fullmatch(part) for part in parts):
        return None
    return match[1].strip()


def shot_heading(line, places, ended=0):
    """{'seconds'?, 'where'?, 'framing'?, 'said', 'rest', 'ends'?} of a line that heads a shot or a part of several, else None. places:
    (time, name) by label and by name. rest: the words left over, a line of the script like any other. ended: when the heading
    before it ended, as storyboards write the shot's stretch (0-3秒, 3-6秒) and not its length."""
    match = SHOT.match(line)
    if not match:
        return None
    # A bracket opened before the number is closed after it: 【镜头1】 has nothing left over.
    rest = match[1] if match[1] is not None else match[2] or ''
    rest, more = rest[:HEADS], rest[HEADS:]
    found = {}
    parts = [part for part in re.split(r'([（(][^）)]{0,40}[）)]|[\s，,/|；;]+)', rest.strip('*_') or '') if part]
    kept = []
    for part in parts:
        words = part.strip('（）()[]【】 \t')
        clock, length = _CLOCK.fullmatch(words), _SECONDS.fullmatch(words.strip('：: '))
        if 'seconds' not in found and clock:
            begins, ends = (int(clock[i]) * 60 + int(clock[i + 1]) for i in (1, 3))
            if ends > begins:
                found.update(seconds=float(ends - begins), ends=float(ends))
                continue
        if 'seconds' not in found and length and float(length[2]) > 0:
            low, high = float(length[1] or 0), float(length[2])
            stretch = length[1] is not None and low < high and low == ended
            found['seconds'] = high - low if stretch else max(low, high)
            if stretch:
                found['ends'] = high
            continue
        kept.append(part)
    rest = ''.join(kept) + more
    label = _WHERE.search(rest[:HEADS])
    if label:
        found.update({'where': places[label[1].upper()]} if label[1].upper() in places else {})
        rest = rest[:label.start()] + rest[label.end():]
    rest = rest.strip('*_[]【】）) \t：:，,、/|-–—.．。;；')
    if 'where' not in found and rest in places:
        found['where'], rest = places[rest], ''
    size = SIZED.match(rest)
    if size:
        found['framing'], rest = size[1], rest[size.end():]
    return dict(found, rest=rest)


# Scene headings without a number ----------------------------------------------------------------------------------
_SIDE_AND_TIME = re.compile(r'[日夜晨昏晚][内內外]|[内內外][日夜晨昏晚]')
_ENGLISH = re.compile(r'^(INT|EXT|INT/EXT|EXT/INT|I/E)\s+([A-Z0-9].*)$')


def loose_heading(line):
    """A scene heading without a number, as scene_place reads one, else None: 内景 客厅 日, 客厅（夜，内）, 外景。街道。夜, EXT STREET - NIGHT.
    It has a side and a time, or begins with 内景 or 外景 and a word or two; 外景：城市全貌，车水马龙…… is a picture."""
    line = line.strip(MARKS)
    english = _ENGLISH.match(line)
    if english and line == line.upper():
        return '%s. %s' % (english[1].replace('I/E', 'INT/EXT'), english[2])
    if len(line) > 30 or line[-1:] in '。！？!?…':
        return None
    words = [word for word in re.split(r'[\s/／、,，。.．·|：:（）()\-–—]+', line) if word]
    if not 2 <= len(words) <= 5 or max(map(len, words)) > 10:
        return None
    both = any(_SIDE_AND_TIME.fullmatch(word) for word in words)
    side, time = (any(word in known for word in words) for known in (prompts.CHINESE_SIDES, prompts.CHINESE_TIMES))
    if not (both or side and time) and not (words[0] in ('内景', '內景', '外景') and len(words) <= 3 and not re.search('[，,。]', line)):
        return None
    return ' '.join(word[::-1] if re.fullmatch(r'[内內外][日夜晨昏晚]', word) else word for word in words)


# Who is only heard ------------------------------------------------------------------------------------------------
_HEARD = re.compile(
    r'(?:画外|畫外|电话|電話|手机|手機|听筒|免提|广播|廣播|收音机|收音機|对讲机|對講機|电视|電視|喇叭|录音|錄音|语音|語音|门外|門外|窗外|墙外|屋外|楼下|楼上|远处|遠處|幕后|系统|系統|机械|电子|电脑|人群|众人)'
    r'.{0,8}(?:声|聲|声音|聲音|音|提示)|.{1,10}的(?:声音|聲音)|.{0,4}[男女童人][声聲]|.{1,10}(?:画外音|畫外音|旁白)'
    r"|(?:.*[\s'’])?(?:voice|radio|intercom|loudspeaker)(?:\s.*)?", re.I)
_OFF = re.compile(r"画外|畫外|(?<![a-z])(?:v\.?\s?o|o\.?\s?s|off[- ]?screen|voice[- ]?over)(?![a-z])", re.I)
_MANNER = re.compile(r'^(.{0,10}?)(?:说|說|道|问|問|答)$|^(.{0,9}[喊吼叫笑骂罵哭])$|^(画外音|畫外音|旁白|内心独白|内心|心声|心想|v\.?\s?o\.?|o\.?\s?s\.?)$', re.I)


def only_a_voice(name):
    """Whether a speaker's name says that somebody is heard and not seen: 电话里女声, 门外男声, WOMAN'S VOICE."""
    return bool(_HEARD.fullmatch((name or '').strip()))


def off_screen(how):
    """Whether the way a line is said tells that whoever says it is not in the picture: 画外, V.O., O.S."""
    return bool(how and _OFF.search(how))


_OVER = re.compile(r'画外音|畫外音|旁白|v\.?\s?o\.?|voice[- ]?over', re.I)
_THOUGHT = re.compile(r"(?:内心|內心)(?:独白|獨白|os|声音|聲音|话|話|想法)?|(?:心里|心裡|心中)(?:话|話|想|os|独白|獨白)|独白|獨白|os|心声|心聲|心想|暗想|默念|"
                      r"to (?:him|her|them)self|thinks|thinking|thought|inner (?:voice|monologue)", re.I)


def _parts(how):
    return [part.strip() for part in re.split(r'[,，、;；/]', how or '') if part.strip()]


def thought(how, line):
    """Whether a line is only thought: the one who has it is in the picture with the lips closed. 心声, 内心独白, and OS as scripts in
    Chinese write it; O.S. in an English one is somebody out of the picture."""
    return any(_THOUGHT.fullmatch(part) and (part.lower() != 'os' or bool(re.search('[\u3400-\u9fff]', line))) for part in _parts(how))


def voice_over(how):
    """Whether a line is said over the picture (画外音, 旁白, V.O.), whoever is in it: 画外喊 is a call from outside it."""
    return any(map(_OVER.fullmatch, _parts(how)))


def besides_voice(how):
    """What the manner of such a line says besides: OS，冷笑 -> 冷笑."""
    return '，'.join(part for part in _parts(how) if not _OVER.fullmatch(part) and not _THOUGHT.fullmatch(part))


def spoken_by(who, known):
    """(name, how) of what stands before a colon when it begins with somebody known and goes on with how they say it: 苏大山画外喊 ->
    苏大山, 画外喊; 郑凯低声说 -> 郑凯, 低声. None when it is only a name."""
    for name in sorted(known, key=len, reverse=True):
        if len(name) > 1 and who != name and who.startswith(name):
            how = who[len(name):].strip()
            match = _MANNER.match(how)
            if match:
                return name, match[2] or match[3] or match[1].strip()
    return None

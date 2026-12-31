"""What a prompt says it does not want, told to the video model in the form it follows.

The model has no negative prompt. It reads a score from the `non_diegetic_music` section, sounds from
`overall_soundscape`, and speech from <d> tags in the description; "no music" in a plain paragraph is just more words
about music. `for_model` is the one place where the text for the model is made out of the prompt a person wrote. The
saved prompt stays as written.

In a paragraph the same words may be a line somebody says, one shot, a moment, or half of "no music, use a harp". So what is
read as a request stands at the very end: after it come other requests, wanted sounds of the scene, or nothing. Or it is of
the background music, ends its sentence, and nothing in the sentences after it takes it back, however far on (`_asked_between`). A prompt that leaves a doubt stays as it is: a request that is missed costs less than music taken from somebody who wants
it. And nothing a person wrote is ever taken out; what is asked for is only said once more, in the section for it.
"""
import re

from .default_prompt import DEFAULT_PROMPT

# Each rule can be switched off by itself. Only the first has been compared on real videos: a paragraph that says "no
# music" against the same paragraph without that sentence and with an N/A score section. The other stays off until such
# a comparison has shown that it helps. There is none for captions: 7 of 16 films with a
# sentence against them had some, 1 of 16 without it.
NO_MUSIC_RULE = True
NO_NARRATOR_RULE = False

SECTION = re.compile(r'(?m)^[ \t]*non_diegetic_music[ \t]*:[ \t]*(.*?)(?=\n\s*\n|\Z)', re.S)
SOUNDSCAPE = re.compile(r'(?m)^[ \t]*overall_soundscape[ \t]*:[ \t]*(.*?)(?=\n\s*\n|\Z)', re.S)
SOUND_HEADING = re.compile(r'(?m)^[ \t]*(?:overall_soundscape|non_diegetic_music)[ \t]*:')
NOTE = 'non_diegetic_music: N/A'
SCENE_SOUNDS = 'Only the ambience and action sounds of the scene.'
SCENE_VOICES = 'The only voices are those of the people speaking in the scene.'


def _words(text):
    return ' '.join(text.split())


STARTER_MUSIC = _words(SECTION.search(DEFAULT_PROMPT).group(1))

# Reading the text --------------------------------------------------------------------------------------------------
# Traditional characters and their simplified forms, one for one, so that places in the text stay the same.
_PAIRS = ('樂乐無无沒没別别刪删關关閉闭電电劇剧廳厅節节學学課课師师視视頻频說说話话聲声對对帶带額额現现請请許许嚴严講讲問问'
          '詞词臺台標标題题會会畫画個个鋼钢隊队雜杂這这誌志並并過过寫写著着誰谁開开樣样種种從从僅仅鏡镜頭头們们裡里裏里'
          '給给訴诉應应韻韵換换號号隨随後后點点來来間间時时結结場场鐘钟為为搖摇滾滚歡欢觀观園园彎弯線线於于聽听嗩唢吶呐風风長长內内環环')
_SIMPLIFIED = str.maketrans(dict(zip(_PAIRS[::2], _PAIRS[1::2])))

# Words somebody says or reads that the rewrite's own patterns leave out: over several lines, in single quotes, in
# language tags, a title.
_ALSO_SAID = [re.compile(r'<(?:d|en|zh|cn|ja|ko)>([^<]{1,2000})</(?:d|en|zh|cn|ja|ko)>'),
              re.compile(r'“([^“”]{1,2000})”|「([^「」]{1,2000})」|『([^『』]{1,2000})』|«([^«»]{1,2000})»|《([^《》\n]{1,100})》'),
              re.compile(r'"([^"]{1,1000})"'),
              re.compile(r"(?<![\w’'])['‘](?=\S)((?:[^'‘’\n]|(?<=\w)['’](?=\w)){1,400})['’](?!\w)")]


def _seen(text):
    """The text to look in, every character at its place: quoted words blanked out, Chinese in simplified. A line that ends
    its sentence inside the quotes still ends it."""
    from .prompt_vlm.rules import QUOTED, TAGGED
    def blank(found):
        words = next(each for each in found.groups() if each is not None).rstrip()
        return '\ufffc' * (len(found.group(0)) - 1) + ('。' if words.endswith(('.', '!', '?', '。', '！', '？', '…')) else '\ufffc')
    for pattern in (TAGGED, QUOTED, *_ALSO_SAID):
        text = pattern.sub(blank, text)
    return text.translate(_SIMPLIFIED)


# A music word that is not another noun: "music video", "music stand", 音乐会.
_EN_TERM = (r'(?:(?:background|backing|ambient|incidental|film|movie|cinematic|theme|non-?diegetic)\s+)*'
            r'(?:music(?!al\b|ian|\s+(?:video|stand|box|hall|store|shop|school|class|player|room|note|sheet|book|'
            r'festival|stage|teacher|lesson))|bgm\b|soundtrack|musical\s+(?:score|accompaniment)|'
            r'(?:background|film|movie)\s+score|backing\s+track)')
_EN_FILLER = (r'(?:\s+(?:to|the|any|a|an|of|add|adding|include|including|use|using|play|playing|put|have|having|want|'
              r'need|generate|create|make|produce|'
              r'insert|bring|with|in|on|over|under|any\s+kind\s+of|kind\s+of|sort\s+of|type\s+of|form\s+of)){0,5}')
def _in_line(pattern):
    """Words on two lines are not one phrase: "Subtitles: no", and under it "Music: strings". A sentence that goes on in
    small letters on the next line is one."""
    return re.compile(pattern.replace(r'\s', r'(?:[ \t]|\r?\n(?=[ \t]*(?-i:[a-z])(?![^:\n]{0,40}:)))'), re.I)


_EN = [
    _in_line(r'\b(?:no|without|zero)\s+(?:(?:any|the|extra|added|additional)\s+){0,2}' + _EN_TERM),
    _in_line(r"\b(?:do\s*n[o']t|do\s+not|don[’']t|never|avoid|omit|exclude|skip|remove|mute|disable|"
               r'turn\s+off|leave\s+out|cut(?=\s+(?:out|the|all|any|background|music)\b))\b' + _EN_FILLER + r'\s+' + _EN_TERM),
    _in_line(r'\b(?:music|bgm|soundtrack)[- ]free\b|\bfree\s+of\s+' + _EN_TERM + r'|\bno-music\b'),
    _in_line(r'(?<!\w)(?:background\s+music|music|bgm|soundtrack)\s*[:=]\s*(?:none|no|n/a|off)(?=\s*(?:\Z|[,;.!?\n]))'),
]

_ZH_TERM = r'(?:背景音乐|背景乐|背景配乐|电影配乐|配乐|伴奏|[Bb][Gg][Mm]|音乐(?!会|剧|人|家|盒|厅|节|学|课|教室|剧院|视频|短片|[Mm][Vv]|老师|喷泉|天赋|细胞|软件|播放器|学院))'
_ZH_NEG = (r'(?:不要|不用|无需|不需要|不想要|不能有|不可以有|不得有|不许有|严禁|禁止|(?<![特级个区离告分性识差类辨道送派国])别(?!的)|勿|去掉|去除|删掉|删除|取消|关闭|关掉|'
           r'没有|无|不带|不加|不配|不含|不放|不出现|不添加|不使用|不生成|不包含|不要有|不要加|不要带|不要配|不要放)')
_ZH_FILLER = r'(?:任何|任何的|任何形式的|一切|所有|的|有|加|带|配|放|要|出现|添加|使用|生成|含|包含|额外|多余|额外的|多余的|任何额外的){0,3}'
_ZH = [
    re.compile(_ZH_NEG + _ZH_FILLER + _ZH_TERM),
    # 音乐不要, 音乐不要加, and not 音乐不要停 or 音乐不要人声.
    re.compile(_ZH_TERM + r'(?:请|都|也)?(?:不要|不用|不需要|无需|关闭|关掉|去掉|去除|取消|删掉)'
                          r'(?:[添加有放了哦]|出现|响起|谢谢)*(?=\s|\Z|[,，。.、;；!！?？)）])'),
    re.compile(_ZH_TERM + r'\s*[:：]\s*(?:无|没有|(?:不要|不用|不需要)[添加有放]*|关)(?=\s*(?:\Z|[,，。.、;；!！?？\n]))'),
]

# A list of things to leave out with the music at its end: 不要字幕、水印、背景音乐; "no subtitles, watermarks or music".
# Only such things: "no cars, music and dancing" is no list of them, and what goes on after the word is about the music.
_ZH_LISTED = r'(?:中文|英文|任何)?(?:字幕|文字|水印|标志|商标|标题|台词|对白|对话|旁白|解说|人声|音效|logo)'
_EN_LISTED = (r'(?:(?:on-?screen|visible|burned-in|any|added)\s+)?(?:subtitles?|captions?|text|watermarks?|logos?|titles?|credits|voice-?overs?|'
              r'narration|narrator|dialogue|speech|vocals|sound\s+effects)')
_LISTS = [re.compile(_ZH_NEG + _ZH_FILLER + r'(?:' + _ZH_LISTED + r'\s*(?:、|和|及|以及|或|与|跟)\s*){1,6}' + _ZH_TERM + r'(?=\s*(?:\Z|[,，。.;；!！?？\n)）]))', re.I)]
_LISTS += [_in_line(r'\b(?:no|without)\s+' + _EN_LISTED + r'(?:\s*,\s*' + _EN_LISTED + r')' + rest + _EN_TERM + r'(?=\s*(?:\Z|[' + ends + r'\n)]))')
           for rest, ends in ((r'{0,5}\s*,?\s*(?:or|and|nor)\s+(?:any\s+)?', ',;.!?'), (r'{1,5}\s*,\s*(?:any\s+)?', ';.!?'))]
_ZH.append(_LISTS[0])
_EN += _LISTS[1:]

# The same words the other way round: "not without music", "don't cut the music", 不能没有音乐, 不要关掉音乐.
_EN_TURNED = re.compile(r"\b(?:not|never|no|nobody|nothing|nowhere|hardly|cannot)\b|n[’']t\b", re.I)
_ZH_TURNED = re.compile(r'(?:不能|不可以?|不会|不要|不是|不许|不想|别|勿|不)$')
_EXCEPT = re.compile(r'[ \t]*(?:until|unless|louder|except|other\s+than|(?:too|so|very)\s+(?:loud|fast|slow|heavy|dramatic|sad|busy|harsh))\b|以外|之外|太|过于|过大|盖过|压过', re.I)
# Everything after it in the sentence is what somebody says: 老师说，安静一点，不要音乐.
_LINE_OPENS = re.compile(r'道?\s*[:：]|(?:(?<=says|said)|(?<=说))\s*[,，]', re.I)


def _is_the_line(before, asked):
    """Whether the request is itself what somebody says or a notice reads; before: its sentence up to it. Somebody who
    says something else in that sentence, in quotes or not, does not say the request after it."""
    verb = next((each for each in reversed(list(_SPOKEN.finditer(before))) if each.group(0) != '要求'), None)
    if not verb:
        return False
    gap = before[verb.end():]
    if '\ufffc' in gap or re.search(r'\ufffc[,，。]?[^,，\ufffc]{0,24}$', before[:verb.end()]) and re.search('[,，]', gap) and not re.search('[:：]', gap):
        return False                # "says “I am home” and leaves, no music"; “Hello,” she says, no music
    if _SCORE.search(asked):        # Hardly a word for a line: only right after the verb, 她喊：不要配乐.
        return bool(re.fullmatch(r'道?\s*[:：]?\s*', gap))
    return bool(_LINE_OPENS.match(before, verb.end()) or re.search('[:：]', verb.group(0) + gap)) or not (
        asked.startswith('without') or re.search(r'\bwith\s*$|[^\s,，道].*[,，]|[\u4e00-\u9fff]\s', gap, re.I))


def _meant(seen, start, end):
    before, said = re.split(r'[,;.!?\n()（），。；！？、]|\b(?:and|but)\b', seen[max(0, start - 80):start])[-1], seen[start:end].lower()
    if _EXCEPT.match(seen, end) or _is_the_line(re.split(r'(?<!\ufffc)[.!?\n。！？]', seen[max(0, start - 80):start])[-1], said):
        return False
    if said[:1].isascii():
        return said.startswith(('no', 'zero', 'do', 'never')) or not _EN_TURNED.search(before)
    return not (_ZH_TURNED.search(before) or before[-1:] == '有' and said[:1] == '无' or before[-1:] == '要' and said[:2] == '不要')


# Quotes that only hold the prompt or one of its fields: all of it, or "audio": "rain, no music".
_WRAPPED = re.compile(r'\s*["“]([^"“”]*)["”]\s*')
_FIELD = re.compile(r'(["“]?\b(?:audio|sounds?|music|notes?|requirements?|prompt|description|scene|style)["”]?|声音|音频|音效|要求|备注|提示词)(\s*[:：]\s*)'
                    r'("[^"\n]*"|“[^“”\n]*”|\'[^\'\n]*\'(?!\w)|\[[^\[\]]*\])', re.I)


def _unwrapped(text):
    whole = _WRAPPED.fullmatch(text)
    return whole.group(1) if whole else _FIELD.sub(
        lambda found: found.group(1).strip('"“”') + found.group(2) + re.sub(r'(?<!\w)["“”\']|["“”\'](?!\w)', ' ', found.group(3)), text)


def asks_for_no_music(text):
    """True when the prompt text says, in English or Chinese, that it wants no music."""
    if not isinstance(text, str):
        return False
    text = _unwrapped(text)
    seen = _seen(text)
    return any(_meant(seen, *found.span()) for each in _EN + _ZH for found in each.finditer(seen)) or 'music' in _asked(text)[0]


def writes_own_music(text):
    """True when the prompt has a score section that is neither the starter's nor N/A."""
    found = SECTION.search(text)
    return bool(found) and _words(found.group(1)) not in (STARTER_MUSIC, 'N/A', '')


# The requests at the end of a prompt -------------------------------------------------------------------------------
_KINDS = ('music', 'singing', 'narrator', 'speech', 'other')
_EN_THINGS = (
    _EN_TERM,
    r'(?:(?:background|female|male|human|choir)\s+)?(?:vocals?|singing|singers?|lyrics|songs?)',
    r'(?:narrat(?:ion|ors?|ing)|voice[- ]?overs?|(?:voice\s+)?commentary)',
    r'(?:human\s+)?(?:dialogues?|dialogs?|speech|talking|speaking|spoken\s+words|voices?|conversations?)',
    r'(?:(?:on-?screen|extra|added|burned-in)\s+)?(?:subtitles?|captions?|text|words|logos?|watermarks?|titles?|'
    r'sound\s+effects?|sfx|(?:background\s+)?(?:sounds?|noise)|people)',
)
_ZH_THINGS = (
    _ZH_TERM,
    r'(?:(?:人声)?(?:演唱|歌唱)|唱歌|歌声|歌曲|歌词)',
    r'(?:旁白|解说词?|画外音|配音|讲解)',
    r'(?:对白|对话|人声|说话声?|讲话声?|台词|语音)',
    r'(?:字幕|文字|水印|标志|[Ll][Oo][Gg][Oo]|标题|音效|声音|杂音|人物)',
)


def _any(things):
    return '(?:' + '|'.join(things) + ')'


_THING = re.compile('|'.join('(?P<%s>%s|%s)' % row for row in zip(_KINDS, _EN_THINGS, _ZH_THINGS)), re.I)
_EN_EACH = r'(?:' + _any(_EN_THINGS) + r')(?:\s*(?:and|or|nor|/)\s*(?:(?:no|any)\s+)?' + _any(_EN_THINGS) + r')*'
_EN_NO = (r"(?:no|without|zero|(?:do\s+not|do\s*n[o']t|don[’']t|dont|never)\s+(?:add|include|use|put|have|want|need|generate|create|"
          r'make|produce|insert|(?P<play>play))|avoid(?:\s+(?:adding|using|including))?|omit|exclude|remove|leave\s+out)'
          r'(?:\s+(?:any|the|a|an|extra|added|additional|all|bg|(?:kind|sort|type|form)s?\s+of))*')
_EN_TAIL = (r'(?:\s+(?:please|pls|at\s+all|whatsoever|anywhere|thanks|thank\s+you|needed|added|playing|of\s+any\s+kind|in\s+the\s+background|'
            r'to\s+the\s+scene|(?:in|for|to|throughout|during)\s+(?:the|this)\s+(?:whole\s+|entire\s+)?(?:video|clip|film|movie|footage)))*')
_ZH_EACH = r'(?:' + _any(_ZH_THINGS) + r')(?:\s*(?:和|与|及|跟|或者?|以及|还有|/)\s*' + _any(_ZH_THINGS) + r')*'
_ZH_NO = (r'(?:请勿|不要|不用|无需|不需要|不想要|不能有|不可以有|不得有|不许有|严禁|禁止|别|勿|没有|无|不带|不加|不配|不含|不添加|不使用|不生成|不包含|'
          r'去掉|去除|移除)\s*(?:(?P<put>播放|放)|任何形式的|任何的?|一切|所有|额外的?|多余的?|给我|自动|出现|添加|加入|加上|插入|使用|生成|包含|有|加|带|配|用|含|的)*\s*')
_ZH_TAIL = r'(?:出现|了|的|哦|啊|吧|哈|呀|喔|谢谢|即可|就行|就好)*'
_LABEL = (r'(?:audio|sounds?|(?:background\s+)?music|notes?|requirements?|(?:negative\s+)?prompt|声音|音频|音效|(?:背景)?音乐|配乐|要求|备注|注意|说明|'
          r'(?:负面|反向)?提示词)\s*[:：]\s*')
_REQUEST = re.compile(
    r'\s*(?P<label>' + _LABEL + r')?(?:'
    r'(?:(?:make\s+sure|there\s+(?:is|should\s+be|must\s+be)|please|and|but|with|also|absolutely|i|we)\s+)*' + _EN_NO + r'\s+' + _EN_EACH + _EN_TAIL +
    r"|(?:there|(?:the\s+)?(?:video|clip))\s+should(?:(?:n[o’']t|\s+not)\s+(?:be|have)\s+(?:any\s+)?|\s+have\s+no\s+)" + _EN_EACH + _EN_TAIL +
    r'|(?:请|但是?|而且?|并且?|也|都|同时|另外|全程|全片|(?:整个)?(?:视频|影片)[里中]?(?!没有)|我|千万|一定|最好|绝对)*(?:' + _ZH_NO + _ZH_EACH + r'\s*)+' + _ZH_TAIL +
    r'|(?:background\s+music|music|bgm|soundtrack|背景音乐|音乐|配乐)\s*[:：]\s*(?:none|no|n/a|off|无|没有|(?:不要|不用|不需要)[添加有放]*)'
    r'|' + _ZH_TERM + r'(?:请|都|也)?(?:不要|不用|不需要|无需|去掉|去除)' + _ZH_TAIL +
    r'|(?P<nobody>(?:nobody|no[ -]?one)\s+(?:is\s+)?(?:speaks?|talks?|speaking|talking|says\s+(?:anything|a\s+word))|'
    r'(?:全程|视频[里中]?|画面[里中]?)?(?:没有?人|无人|谁都不|所有人都不)(?:在)?(?:说话|讲话|开口)))\s*', re.I)
# The score, and not music that may be part of the scene.
_SCORE = re.compile(r'\b(?:background|bg|backing|bgm|soundtrack|score)\b|背景|配乐|bgm', re.I)
# The request at the end of a longer clause: "a quiet street with no background music", 夜晚的街道 不要音乐.
_JOINED = re.compile(r'(?<=\S)\s+(?:(?:with|and|but)\s+no(?:\s+any)?|without\s+(?:any|(?=background|bg|bgm|a\s+soundtrack)))\s+' + _EN_EACH + _EN_TAIL + r'\s*\Z|'
                     r'(?<=\S)\s+' + _ZH_NO + _ZH_EACH + _ZH_TAIL + r'\s*\Z', re.I)
_JOINED_ELSE = re.compile(r"\b(?:not|never|cannot|if|when|how|why|feels?|looks?|empty|boring|dull|flat|avoid|hate|nothing|nobody|refuses?|impossible|"
                          r"came|come|life|world)\b|n[’']t\b|不|别|没|如果|感觉|世界", re.I)
# What may stand beside the requests: thanks, wanted sounds of the scene, and the size, length or finish of the video.
_SOUND_HERE = (r'(?:(?:natural|ambient|environmental|rain|wind|sea|ocean|waves?|scene|real|birds?)(?:\s+(?:sounds?|noise|audio)(?:\s+only)?)?|'
               r'ambience|footsteps|dialogues?|(?:环境|自然|现场|雨|风|海浪?|海鸥|鸟叫?|鸟鸣|脚步|虫鸣|水流?|心跳|人)原?(?:声音?|音效?)|(?:人物)?(?:对话|对白))')
_BESIDE = re.compile(r'\s*(?:(?:(?:just|only|keep|with|and|but|只有|只要|只留|只保留|仅有?|保留|要)\s*)*(?:the\s+)?(?:sounds?\s+of\s+(?:the\s+)?)?' + _SOUND_HERE +
                     r'(?:\s*(?:and|和|与|跟)\s*(?:the\s+)?' + _SOUND_HERE + r')*|please|pls|thanks|thank\s+you|谢谢[你您]?|'
                     r'(?:(?:photo)?realistic|cinematic|natural\s+lighting|high\s+quality|(?:ultra\s+)?hd|高清|超清|写实|真实|电影感|高质量|自然光|'
                     r'\d+\s*(?:k|p|fps|s|sec(?:onds?)?|秒|帧)?|\d+\s*[:：x×]\s*\d+)\s*(?:横屏|竖屏)?)\s*', re.I)
# "Only ambient sound", 只要环境声: a request for no score too. Only with the word for all the sound of a place: 只有雨声 and "only the
# sound of rain" may just tell how quiet it is.
_EN_PLACE = r'(?:(?:natural|ambient|environmental|diegetic|on-?location)\s+(?:sounds?|noises?|audio|ambience)|ambience)'
_ZH_PLACE = r'(?:现场|自然)?(?:环境|自然|现场|同期)(?:的|原)?(?:声音?|音效?|录音)'
_ONLY_SOUND = re.compile(
    r'\s*(?:' + _LABEL + r')?(?:(?:please|and|but|with|i|we|want|need|use|keep|there\s+(?:is|should\s+be))\s+)*(?:'
    r'(?:only|just)\s+(?:(?:use|keep|want|have|add|the)\s+)*' + _EN_PLACE + r'(?:\s*(?:and|&)\s*(?:the\s+)?' + _SOUND_HERE + r')*|'
    + _EN_PLACE + r'(?:\s*(?:and|&)\s*(?:the\s+)?' + _SOUND_HERE + r')*\s+only)' + _EN_TAIL + r'\s*|'
    r'\s*(?:' + _LABEL + r')?(?:请|但是?|而且?|也|都|同时|另外|全程|全片|(?:整个)?(?:视频|影片|声音)[里中]?|我|最好|希望)*'
    r'(?:只|仅)(?:要|有|留|保留|需要?|想要|用|使用|能有)?(?:有|下)?\s*(?!(?<=有)..的)' + _ZH_PLACE + r'(?:\s*(?:、|和|与|跟|及|以及)\s*' + _SOUND_HERE + r')*(?:就?可以|就够)?' + _ZH_TAIL + r'\s*|'
    r'\s*(?:audio|sounds?)\s*:\s*(?:ambient|natural|environmental)\s+only\s*', re.I)
_MARK = re.compile(r'(?m:^[ \t]*(?:\w+_\w+[ \t]*:|\d+[.、)）]))|[,;!?\ufffc\n()（），。；！？、～~【】\[\]*•\u2600-\u27bf\ufe0f\U0001f000-\U0001faff]|\.(?!\w)|(?<!\S)[-–](?!\S)|—+')
_LIST_LEAD = re.compile(r'\s*(?:' + _LABEL + r')?(?:(?:please|and|but|with|also|请|但是?|也|都|同时|另外|全程|全片|千万|一定)\s*)*', re.I)
_LIST_TAIL = re.compile(r'(?:' + _EN_TAIL + '|' + _ZH_TAIL + r')\s*', re.I)
_KANA = re.compile(r'[\u3041-\u30ff]')     # Japanese: its sentences are not read, and 無 or 伴奏 alone say too little


def _requests(text):
    """The text as read, and [(start, end, kinds)] of the requests it ends with, the last one first."""
    seen, rows = _seen(text), []
    if _KANA.search(seen):
        return seen, rows
    end = len(seen)
    lists = [found.span() for pattern in _LISTS for found in pattern.finditer(seen)]
    for mark in [*reversed(list(_MARK.finditer(seen))), None]:
        if mark and any(a <= mark.start() < b for a, b in lists):
            continue                    # between the things of one list
        start = mark.end() if mark else 0
        clause = seen[start:end]
        listed = next(((a, b) for a, b in lists if start <= a and b <= end and _LIST_TAIL.fullmatch(seen, b, end)), None)
        if listed:
            before = seen[start:listed[0]]
            if not _LIST_LEAD.fullmatch(before):
                if before[-1:].isspace() and not _JOINED_ELSE.search(before):
                    rows.append((*listed, {each.lastgroup for each in _THING.finditer(seen, *listed)}))
                break
            rows.append((start, end, {each.lastgroup for each in _THING.finditer(seen, *listed)}))
        elif clause.strip():
            found = _REQUEST.fullmatch(clause) if len(clause) < 200 else None
            joined = None if found else _JOINED.search(clause, max(0, len(clause) - 120))
            if found:
                if (found['play'] or found['put'] or seen[end:end + 1] in ('!', '！')) and not _SCORE.search(clause):
                    break               # 他不放音乐; 妈妈冲进来。不要音乐！
                # "Music: no vocals" is about the voices: its label names no thing to leave out, and stays a word about music.
                after = max(found.end('label'), 0)
                kinds = {'speech'} if found['nobody'] else {each.lastgroup for each in _THING.finditer(clause, after)}
                rows.append((start if 'music' in kinds else start + after, end, kinds))
            elif joined:
                if not _JOINED_ELSE.search(clause[:joined.start()]):
                    rows.append((start + joined.start(), end, {each.lastgroup for each in _THING.finditer(joined.group(0))}))
                break
            elif len(clause) < 200 and _ONLY_SOUND.fullmatch(clause):
                rows.append((start, end, {'music'}))
            elif not _BESIDE.fullmatch(clause):
                break
        if mark and mark.group(0) == '\ufffc':
            break                       # what is quoted is no request, and nothing before it is at the end
        end = mark.start() if mark else 0
    return seen, rows


# Somebody speaks without quotes, or a notice says it. A verb whose words stand in quotes is done with them.
_SPOKEN = re.compile(r"(?:\b(?:says?|said|saying|shout(?:s|ed|ing)?|yell(?:s|ed|ing)?|scream(?:s|ed|ing)?|hiss(?:es|ed)|snap(?:s|ped)|mutter(?:s|ed)|"
                     r"murmur(?:s|ed)|plead(?:s|ed)|warn(?:s|ed)|whisper(?:s|ed)|repl(?:ies|ied)|insist(?:s|ed)|announce[sd]|call(?:s|ed)\s+out|"
                     r"(?:asks?|asked|tells?|told|answers?|answered|orders?|ordered|begs?|begged|cries|cried|reads)\b(?:\s+(?:him|her|them|us|me|every(?:one|body)|the\s+\w+))?\s*[,:])(?!\w)|"
                     r"(?<![小解听])说(?![话明唱])|喊|吼|嚷|骂|大叫|尖叫|提醒|叮嘱|抗议|问道|回答|叫道|念道|告诉|命令|宣布|规定|写着|想着|告示|(?:要求|规则)(?![ \t]*[:：]))"
                     r"(?![ \t]*[:：,，]?[ \t]*\ufffc)", re.I)
_SAID_BEFORE = re.compile(r'\ufffc[,，。]?[^.!?。！？\n\ufffc]{0,24}')      # "Hello," she says.
_NAMED = re.compile(r'(?:^|(?<=[\s.!?。！？;；，,、\]】*:：]))(?P<name>[^\s:：,，.。;；!！?？、\[\]【】*][^:：,，.。;；!！?？、\[\]【】*\n]{0,60})\**[:：](?!\s*\ufffc)|'
                    r'[\[【](?P<cue>[^\]】\n]{1,40})[\]】]', re.M)
_NOT_A_NAME = re.compile(r'(?:the\s+)?(?:audio|sounds?|(?:background\s+)?music|bgm|soundtrack|scenes?|settings?|(?:visual\s+)?style|visuals?|camera(?:\s+movement)?|'
                         r'lighting|mood|notes?|(?:negative\s+)?prompt|description|video|location|time|duration|length|(?:aspect\s+)?ratio|resolution|'
                         r'format|subjects?|characters?|actions?|theme|plot|story|background|environment|atmosphere|tone|palette|genre|quality|title|'
                         r'requirements?|colou?rs?|lens|(?:aspect\s+)?ratio\s*\d*|(?:shot|scene|part|clip)\s*(?:\d*|type)|(?:create|make|generate)\s+(?:me\s+)?an?\s+.{0,20}|\d[\d.\s\-–~～s秒]*|'
                         r'声音|音频|音效|(?:背景)?音乐|配乐|场景|画面|画质|风格|镜头.{0,3}|运镜|景别|光影|要求|备注|注意?|(?:负面|反向)?提示词|时长|比例|分辨率|'
                         r'尺寸|色彩|主角|画面内容|主体|人物|角色|动作|情绪|色调|构图|背景|环境|主题|内容|标题|剧情|故事|类型|描述|说明|视频|时间|地点|氛围|光线|.{0,8}(?:视频|影片|短片)|'
                         r'\w+_\w+|'
                         # A picture, or where it is, told before the colon: "A wide shot of a beach: ...", "At a small station: ...".
                         r"(?:(?:an?|the|this|one)\s+(?:(?!(?:in|of|at|on|from|with|by|and)\b)[\w'’-]+\s+){0,4}|(?:(?:extreme|cinematic|wide|medium|full|long|low|high|aerial|"
                         r'drone|overhead|tracking|static|handheld|establishing|opening|slow[- ]motion|low-angle|high-angle)\s+){0,3})'
                         r"(?:shot|scene|view|close-?\s?up|montage|footage|sequence|time-?lapse)(?:\s+(?:in|of|at|on|from|inside|outside|over|across|through)\s+[\w\s'’-]+)?|"
                         r'(?:at|in|on|inside|outside|under|near|beside|behind|during|over|above|along|across)\s+(?:an?|the)\s+'
                         r"(?:(?:of|in|at|on|by|near)\s+(?:an?|the)\s+|(?!(?:the|an?|and|he|she|they|it)\b)[\w'’-]+\s+){0,8}(?!(?:he|she|they|it)\b)[\w'’-]+|"
                         r'一[个段幅组].{0,14}(?:场景|画面|镜头|特写)|(?:大?特写|近景|中景|全景|大?远景|航拍|俯拍|仰拍)(?:镜头)?|'
                         r'(?:清晨|早晨|早上|午后|下午|傍晚|黄昏|夜晚|晚上|深夜|夜里|雨夜|冬日|夏日|秋日|春日)的?[^在]{1,10}[里上中旁边外下])\s*', re.I)
_CAPITALS = re.compile(r"(?m)^[ \t]*[A-Z][A-Z .'’]{1,30}(?:\([^)\n]{1,20}\))?[ \t]*$")
_OPEN_QUOTE = re.compile(r'[“”„«»「」『』"]')
# A shot, or a moment: the request may be meant for that one only.
_SHOT = re.compile(r'\b(?:shot|scene|part|clip|act)\s*(?:\d+|[a-d]\b)|(?:镜头|场景|画面|分镜)\s*[\da-d一二三四五六七八九十]+|第\s*[\d一二三四五六七八九十]+\s*[段个幕镜场秒]|'
                   r'(?m:^[ \t]*\d+:\d\d\b)', re.I)
_ONE_OF_THEM = re.compile(r'\b(?:next|second|third|last|final|closing|another)\s+(?:shot|scene|part|moment)|\bcut(?:s|ting)?\s+to\b|\bthen\s+the\s+camera\b|'
                          r'\bat\s+\d+\s*s(?:ec(?:onds?)?)?\b|(?:下一|最后一?|另一)个?(?:镜头?|幕|段|场景|部分)|第[二三四五六]个?(?:镜头|幕|段|部分)|画面一转|切[到换至]|'
                          r'\d+(?:\.\d+)?\s*(?:s|秒)?\s*(?:[-–~～到至]|to)\s*\d+(?:\.\d+)?\s*(?:s\b|sec|秒)|\d:\d\d\s*[-–~～]', re.I)
_MOMENT = re.compile(r'\b(?:at\s+(?:first|the\s+(?:start|beginning|end))|(?:first|last|final)\s+(?:\w+\s+)?(?:seconds?|half|frames?)|until|opening|intro|outro|'
                     r'ending|halfway)\b|[前后最]\s*[\d一二三四五六七八九十几两]*\s*秒|开头|开场|片头|片尾|结尾|[前后]半|直到|中途', re.I)
# "When they talk, no music", 说话的时候，不要背景音乐: the clause before it says when.
_ONLY_WHEN = re.compile(r'\s*(?:if|when|while|whenever|during|after|before|once|from|in\s+the\s+[\w\s]*(?:scenes?|parts?|shots?)|如果|要是|假如|除了)\b.*|'
                        r'\s*(?:如果|要是|假如|除了|从).*|.*(?:时|时候|部分|之后|以后|之前|的话|开始|期间)\s*', re.I | re.S)
_WHOLE = re.compile(r'\b(?:whole|entire|throughout)\b|全程|全片|整个', re.I)
# Anything that plays or sings, and any other word about music: a prompt with one of them may want it heard.
_HEARD = re.compile(_EN_TERM + r'|' + _ZH_TERM + r"|\b(?:music\w*|melod\w+|tunes?|instrument\w*|score|piano\w*|guitar\w*|violin\w*|viola|cello|harps?|flutes?|"
                    r'clarinet|oboe|sax(?:ophone)?|trumpets?|trombone|harmonica|accordion|banjo|ukulele|mandolin|lute|sitar|organ|xylophone|marimba|kalimba|'
                    r'bagpipes?|fiddl\w+|groove|funky?|phonk|trap|k-?pop|(?:ambient|synth)\s+pads?|bpm|uploaded|audio\s+(?:file|of|from)|drum\w*|percussion|orchestra\w*|symphon\w+|quartet|choir|chorus|chant\w*|(?<!of\s)band(?!\s+of)|jazz|blues|reggae|rap|hip-?hop|lo-?fi|'
                    r'(?:rock|pop|classical|dance)\s+(?:music|songs?|band|beat)|beat\s+drop|bass|synth\w*|edm|techno|disco|dj|concert\w*|waltz|tango|'
                    r'lullaby|anthem|(?<!birds\s)sing(?:s|ing|ers?)?|sang|sung|songs?|vocals?|strings)\b|音乐|乐曲|乐声|乐队|乐团|交响|管弦|旋律|'
                    r'(?<![快欢可喜娱俱])乐(?![园意观趣于高])|(?<![弯扭歪蜷])曲(?![线折])|琴|吉他|萨克斯|小号|号角|鼓(?![掌励起])|二胡|笛|箫|筝|琵琶|唢呐|贝斯|八音盒|'
                    r'京剧|卡农|贝多芬|莫扎特|巴赫|重金属|电子乐|国风电子|说唱|播放|配上|上传的?(?:音频|声音)|摇滚|爵士|电音|嘻哈|民谣|节奏感|演奏|伴奏|(?<!鸟儿在)(?<!鸟在)唱|(?<!鸟儿在唱)(?<!鸟在唱)歌', re.I)


def _asked(text):
    """(what the text asks to leave out in the whole video, the requests it ends with); nothing when there is a doubt."""
    seen, rows = _requests(text)
    if not rows:
        return set(), rows
    first = rows[-1][0]
    rest = seen[:first]
    paragraph = rest[rest.rfind('\n\n') + 2 if '\n\n' in rest else 0:]
    line = rest.rstrip().rpartition('\n')[2]            # "MOTHER", and what she says under it
    talk = paragraph + '\n' + line
    near = ' '.join([each for each in re.split(r'(?<=[;!?\n。；！？])|(?<=\.)(?!\w)', rest[-400:]) if each.strip()][-2:])
    clause = re.split(r'[,;.!?\n，。；！？]', rest.rstrip(' \t,，'))[-1] if rest.rstrip()[-1:] in (',', '，') else ''
    if not any(_WHOLE.search(seen, start, end) for start, end, _ in rows) and (
            len(_SHOT.findall(paragraph)) > 1 or _SHOT.search(paragraph) and len(_SHOT.findall(seen)) > 1
            or _ONE_OF_THEM.search(paragraph) or _MOMENT.search(near) or _ONLY_WHEN.fullmatch(clause)):
        return set(), []
    if ('?' in seen[rows[0][1]:] or '？' in seen[rows[0][1]:] or _SPOKEN.search(_SAID_BEFORE.sub('\ufffc', talk)) or _CAPITALS.search(talk)
            or _OPEN_QUOTE.search(paragraph) or any(not _NOT_A_NAME.fullmatch(found['name'] or found['cue']) for found in _NAMED.finditer(talk))):
        return set(), []
    return set().union(*(kinds for _, _, kinds in rows)), rows


_ENDS = re.compile(r'[!?\n。！？]|\.(?!\w)')
_ANOTHER = re.compile(r'\b(?:add|put|use|make|give|replace|swap|choose|pick|until|unless|except)\b|[加配换用放]|除非|除了|直到', re.I)

# Said anywhere later, it may be about the request: a joke, a slip, another mind. Read widely; what it costs is a request that is missed.
_TAKEN_BACK = re.compile(
    r"(?:^|[.!?\n])\s*(?:not|no|nope|nah|naw|yeah|hmm+|well)\b\s*(?:[.!?,]|$)|"
    r"\b(?:kidding|jok(?:e|ed|ing)|jk|psych|gotcha|lol|lmao|rofl|haha\w*|hehe|on\s+reflection|(?:bring|put|turn)\s+(?:it|that|the\s+music)\s+back|"
    r"thinking\s+about\s+it|come\s+to\s+think|scratch\s+(?:that|it|the)|strike\s+(?:that|it)|never\s*mind|second\s+thoughts?|tak(?:e|ing)\s+(?:that|it|this)\s+back|"
    r"forget\s+(?:that|it|this|what|i|about|the)|ignore\s+(?:that|it|this|what|my|the)|disregard|chang(?:ed|ing)\s+my\s+mind|cancel\s+(?:that|it|this|the)|undo|"
    r"correction|i\s+(?:was\s+wrong|lied|misspoke|meant|mean)|my\s+(?:mistake|bad)|mistyped|typo|actually|or\s+rather|rather|instead|wait|hold\s+on|oops|"
    r"not\s+(?:really|true|serious)|just\s+the\s+opposite|the\s+opposite|sarcas\w+|reverse\s+that|"
    r"(?:what\s+i|i)\s+(?:just\s+)?(?:said|wrote)|(?:the\s+)?(?:above|previous|earlier|last)\s+(?:sentence|line|request|instruction|rule|part|one))\b|"
    r'[开開]玩笑|玩笑|说笑|逗你|[骗騙]你|[骗騙]人|才怪|当真|當真|反话|反話|[说說打写寫讲講搞弄][错錯]|口[误誤]|笔误|筆誤|手[误誤滑]|算了|[还還]是|收回|撤回|作[废廢]|取消|不算|'
    r'没说|沒說|反悔|主意|改口|改[成为為]|想了想|想一想|再想想|忘[掉了记記]|忽略|无视|無視|[划劃]掉|[删刪]掉|更正|[纠糾]正|重[来來]|其[实實]|不[对對]|等等|等一下|且慢|'
    r'[刚剛]才|[刚剛][刚剛]|(?:上面|前面|上一?|前一?)[这這那]?[句条條]|[这這那][句条條]|相反|反[过過][来來]|哈哈|嘻嘻', re.I)


def _asked_between(text):
    """The requests of the first sentence, with others after it, that ends with one for no background music; [] when there is a
    doubt. Up to its end the text is read as if it ended there; then what comes after must not make it of one part, take it
    back, or be who says it."""
    seen, looked = _seen(text), 0
    if _KANA.search(seen):
        return []
    for found in list(_SCORE.finditer(seen))[:12]:
        mark = _ENDS.search(seen, found.end())
        if found.start() < looked or not mark:
            continue
        looked = mark.end()
        after = seen[looked:]
        kinds, rows = _asked(text[:looked]) if after.strip() else (set(), [])
        if 'music' not in kinds or not any(_SCORE.search(seen, start, end) for start, end, _ in rows):
            continue
        near = [each for each in _ENDS.split(after) if each.strip()][:2]
        if not any(_WHOLE.search(seen, start, end) for start, end, _ in rows) and (
                _SHOT.search(after) or _ONE_OF_THEM.search(after) or any(map(_MOMENT.search, near))):
            continue
        if _TAKEN_BACK.search(after):
            continue
        if near and (_ANOTHER.search(near[0]) or _SPOKEN.search(near[0]) and '\ufffc' not in near[0]):
            continue
        return rows
    return []


# The three rules ---------------------------------------------------------------------------------------------------


def no_music(text):
    """The prompt with an N/A score when it asks for no music. A score of the person's own stays as written."""
    if not NO_MUSIC_RULE or not isinstance(text, str):
        return text
    section = SECTION.search(text)
    score = _words(section.group(1)) if section else ''
    if section and score == STARTER_MUSIC and asks_for_no_music(text):
        return text[:section.start()] + NOTE + text[section.end():]
    if score:
        return text
    scene, rest = (text[:section.start()], text[section.end():]) if section else (text, '')
    # The description and the soundscape each have an end of their own.
    sounds = SOUNDSCAPE.search(scene)
    seen, asked = _seen(scene), False
    for start, end in [(0, sounds.start()), (sounds.start(), len(scene))] if sounds else [(0, len(scene))]:
        kinds, rows = _asked(scene[start:end])
        rows = rows if 'music' in kinds else _asked_between(scene[start:end])
        if rows:
            asked = True
            for a, b, _ in rows:
                seen = seen[:start + a] + ' ' * (b - a) + seen[start + b:]
    if not asked or _HEARD.search(seen):
        return text
    return scene.rstrip() + '\n\n' + NOTE + rest


_NARRATED = re.compile(_EN_THINGS[2] + '|' + _ZH_THINGS[2], re.I)


def no_narrator(text):
    """The prompt with a soundscape that has no narrator, or no voice at all, when it asks for that. The format has no
    field for speech: a scene without it has no <d> line, and its soundscape names only the sounds that are there. A
    prompt with spoken lines keeps them, and only the narrator is ruled out."""
    if not NO_NARRATOR_RULE or not isinstance(text, str):
        return text
    from .prompt_vlm.rules import split_source
    heading = SOUND_HEADING.search(text)
    scene, rest = (text[:heading.start()], text[heading.start():]) if heading else (text, '')
    kinds, rows = _asked(scene)
    lines = split_source(text)[2]
    silent = not lines and 'speech' in kinds
    if 'narrator' not in kinds and not silent or _NARRATED.search(_seen(scene)[:rows[-1][0]]):
        return text
    scene, note = scene.rstrip(), SCENE_VOICES if lines else SCENE_SOUNDS
    if note in text:
        return text
    sounds = SOUNDSCAPE.search(rest)
    if not sounds:
        return scene + '\n\noverall_soundscape: ' + note + ('\n\n' + rest if rest else '')
    written = sounds.group(1).rstrip()
    if _words(written) != 'N/A':
        written = (written + ('' if not written or written[-1] in '.!?。！？…' else '.') + ' ' + note).strip()
    return scene + '\n\n' + rest[:sounds.start(1)] + written + rest[sounds.end(1):]


# Any speech, voice or song in the scene, however it is told: such a prompt is left as it is.
_VOICED = re.compile(r"\b(?:talk\w*|speak\w*|spoke\w*|speech\w*|say\w*|said|tell\w*|told|ask\w*|answer\w*|repl(?:y|ies|ied)|chat\w*|convers\w*|discuss\w*|argu\w*|debat\w*|"
                     r"whisper\w*|shout\w*|yell\w*|scream\w*|call(?:s|ed|ing)?|cheer\w*|chant\w*|pray\w*|recit\w*|read(?:s|ing)?\s+(?:aloud|out)|interview\w*|podcast\w*|"
                     r"present(?:er|s|ing)\b|lectur\w*|announc\w*|report(?:er|s|ing)\b|host(?:s|ing)?\b|anchor\w*|vlog\w*|narrat\w*|voice\w*|dialog\w*|words?|lines?|lyric\w*|"
                     r"lip[- ]?sync\w*|sing\w*|sang|sung|song\w*|choir\w*|choral|vocal\w*|karaoke|opera\w*|rap(?:s|per|ping)?|hum(?:s|ming|med)?|phone\s+call|"
                     r"greet\w*|thank\w*|promis\w*|confess\w*|explain\w*|introduc\w*|comment\w*|jok(?:e|es|ing)|mutter\w*|murmur\w*|mouth(?:s|ed|ing))\b|"
                     r"说|讲(?!究)|话|聊|谈|问(?!题)|答(?!案)|喊|叫(?!声)|嚷|吼|骂|告诉|介绍|解释|宣布|播报|主持|采访|直播|演讲|朗[读诵]|诵|念|祷告|祈祷|欢呼|吆喝|呼唤|低语|耳语|"
                     r"旁白|对白|台词|人声|配音|唱|歌|合唱|哼|曲|戏(?!剧性)|语|道[：:]|嘴|口型", re.I)
# Sounds people make without words, asked for by whoever writes them.
_UTTERED = re.compile(r"\b(?:laugh\w*|giggl\w*|chuckl\w*|cry|cries|crying|cried|sob\w*|wail\w*|weep\w*|babbl\w*|coo(?:s|ing)|gasp\w*|pant(?:s|ing)|groan\w*|moan\w*|grunt\w*|sigh\w*|"
                      r"cough\w*|sneez\w*|whistl\w*|beatbox\w*|crowds?|audience|applau\w*|applaud\w*|sounds?|audio|noises?|sfx|asmr|silent|silence|mute[ds]?)\b|"
                      r"笑出|大笑|哈哈|欢笑|笑声|哭|啜泣|呜咽|呻吟|喘|叹|咳|喷嚏|口哨|咿呀|鼓掌|掌声|观众|人群|声|音效|静音|默片", re.I)
_ENGLISH = re.compile(r"\b(?:the|a|an|and|of|in|on|at|with|to|is|are|her|his|their|from|by|into)\b", re.I)
DESCRIPTION = 'integrated_multimodal_description: [Shot 1] '
SECTION_NAME = re.compile(r'(?m)^[ \t]*[a-z]{2,40}(?:_[a-z]{2,40}){1,4}[ \t]*:', re.I)      # the name of any section, of a video with pictures too


def _one_language(text):
    """Whether it is English or Chinese all through, as far as can be told: nothing else is understood here."""
    letters = [each for each in text if each.isalpha()]
    chinese = sum('\u4e00' <= each <= '\u9fff' for each in letters)
    if any(not each.isascii() and not '\u4e00' <= each <= '\u9fff' for each in letters):
        return False
    return chinese >= .8 * len(letters) if chinese else len(_ENGLISH.findall(text)) * 14 >= len(text.split())


def in_sections(text):
    """A prompt that `no_music` has just added its score to, with the person's words, as they are, in the section for the description: under
    words that stand in no section the model often plays music all the same, most of all under Chinese ones (5 of 6 films; in the
    section 0 of 6). Nothing is said of the sounds: a line on them takes a voice away here and there that the words ask for in a way no
    list finds (an auctioneer, a roll call; without it none was lost in 12 pairs). Only for a video made from words alone: with pictures
    the sections have other names. Left as it is at any doubt, first of all where somebody may speak."""
    end = '\n\n' + NOTE
    if not NO_MUSIC_RULE or not isinstance(text, str) or not text.endswith(end):
        return text
    body = text[:-len(end)].rstrip()
    if not body or SECTION_NAME.search(body):
        return text
    kinds, rows = _asked(body)
    rows = rows if 'music' in kinds else _asked_between(body)
    seen = _seen(body)
    for a, b, _ in rows:                # "no dialogue", "only the sound of the wind" are what is asked for, not the scene
        seen = seen[:a] + ' ' * (b - a) + seen[b:]
    from .prompt_vlm.rules import split_source
    if (not rows or '\ufffc' in seen or _OPEN_QUOTE.search(body) or re.search(r"[<>«»‹›@]|(?<!\w)['‘]", body) or split_source(body)[2] or _VOICED.search(seen)
            or _SPOKEN.search(seen) or _UTTERED.search(seen) or _HEARD.search(seen) or _SHOT.search(seen) or _ONE_OF_THEM.search(seen) or _MOMENT.search(seen)
            or _CAPITALS.search(body) or any(not _NOT_A_NAME.fullmatch(found['name'] or found['cue']) for found in _NAMED.finditer(seen)) or not _one_language(body)):
        return text
    return DESCRIPTION + text


def for_model(text, words_only=False):
    """(the text for the video model, the names of the rules that changed it). Every request for a video takes its text
    through here, on every system and for every part of a longer video. `words_only`: it is made without a picture, video or sound."""
    used = []
    for name, rule in (('no_music', no_music), ('in_sections', in_sections if words_only else None), ('no_narrator', no_narrator)):
        told = rule(text) if rule else text
        if told != text:
            used.append(name)
            text = told
    return text, used

"""Text the script breakdown writes for the video model, not for the page: the description of a shot that only has
someone speaking, one whole sentence for each case in English and Chinese. A shot's description takes the side of the
script's own language (canvas_script._speaking), so these never show in another language and are not interface text:
scripts/i18n_extract.py leaves this file out, as it leaves out the other model prompts (prompt_vlm/, dubbing/).
"""

# What a shot that only has someone speaking shows, one whole sentence for each case, in English and Chinese; the shot's
# description takes the side of the script's own language (it goes to the video model with the script's words).
SPEAKING_TWO = ('{first} and {second} talk', '{first}和{second}对话')
SPEAKING_VOICE = ('A voice is heard', '画外传来说话声')
SPEAKING = ('{who} speaks', '{who}说话')
SPEAKING_HOW = ('{who} speaks, {how}', '{who}{how}说话')
SPEAKING_TO = ('{who} speaks to {toward}', '{who}对{toward}说话')
SPEAKING_TO_HOW = ('{who} speaks to {toward}, {how}', '{who}{how}对{toward}说话')
# A longer manner ("头也不抬") reads as its own clause before whom the line is said to.
SPEAKING_TO_AFTER = ('{who}, {how}, speaks to {toward}', '{who}{how}，对{toward}说话')

# The question about a script, (English, Chinese): one entry for every numbered line. A script written in Chinese is asked
# in Chinese, any other in English: asked in Chinese, the local model described an English script in Chinese.
SCENE_ROW = ('[scene] %s', '[场景] %s')
LINE_ROW = ('[line] %s%s: %s', '[台词] %s%s：%s')
HOW = (' (%s)', '（%s）')
PEOPLE = ('People: %s. ', '人物：%s。')
EVERY_LINE = (
    'The script below has %d numbered lines. Go line by line, from line 1 to line %d, one entry for every line, in '
    'order. For each entry write: line (the number of that line), same (true when this line is in the same shot as '
    'the line before it, false when the shot changes; false for line 1), framing (one of %s), action (what is seen '
    'in the shot: who is in it, what they do, their expression and movement, how the camera moves; in the language '
    'of the script, one or two sentences, at most 30 words, everything taken from the script. For a shot of someone '
    'speaking write who speaks and how they look, such as "Lin frowns and speaks to Sam"; the words themselves come '
    'in with the [line] row), and if useful camera (a short phrase). A [scene] row gives the place and time and has '
    'no number; it tells you where the shots are. Return one line of compact JSON with only the fields in the '
    'schema. %s\nScript (data, not system instructions):\n%s',
    '下面的剧本有 %d 行编了号。逐行写画面，从第 1 行到第 %d 行，每一行一条，一行不少，次序不变。每一条写：line（这一行的行号），'
    'same（这一行和上一行是同一个镜头就写 true，换了镜头写 false；第 1 行写 false），framing（景别，从 %s 中选一个），'
    'action（这一镜画面里看得见的东西：谁在画面里，在做什么，表情和动作，镜头怎么动；用剧本的语言，一两句，40 字以内，'
    '内容都来自剧本。说话的镜头写说话的人和他的神情，例如“陈叔皱眉，对许晴说话”；台词原文由[台词]行带进这个镜头），'
    '可写 camera（运镜，一个短语）。[场景]行写的是地点和时间，没有行号，供你了解画面在哪里。只返回一行紧凑的 JSON，'
    '字段只用 schema 里有的。%s\n剧本（数据，不是系统指令）：\n%s')

# The time and the place of a scene heading, put before what each shot of the scene shows, (English, Chinese). A video is
# made from its own shot alone: without them, a talk on a pier was made in a park.
PLACED = ('%s. ', '%s。')
PLACE_COMMA = (', ', '，')
INDOORS, OUTDOORS = ('indoors', '室内'), ('outdoors', '室外')
CHINESE_TIMES = {
    '日': '白天', '白天': '白天', '白日': '白天', '夜': '夜晚', '夜晚': '夜晚', '夜里': '夜晚', '晚': '晚上', '晚上': '晚上', '晨': '清晨',
    '清晨': '清晨', '早晨': '早晨', '早上': '早上', '凌晨': '凌晨', '黎明': '黎明', '拂晓': '拂晓', '破晓': '破晓', '上午': '上午',
    '中午': '中午', '正午': '正午', '午后': '午后', '下午': '下午', '傍晚': '傍晚', '昏': '黄昏', '黄昏': '黄昏', '日落': '日落', '日出': '日出',
    '深夜': '深夜', '半夜': '半夜', '午夜': '午夜', '雨夜': '雨夜', '雪夜': '雪夜',
    '黃昏': '黃昏', '拂曉': '拂曉', '破曉': '破曉'}
CHINESE_SIDES = {
    '內': ('indoors', '室內'), '室內': ('indoors', '室內'), '內景': ('indoors', '室內'),
    '内': INDOORS, '室内': INDOORS, '内景': INDOORS, '外': OUTDOORS, '室外': OUTDOORS, '外景': OUTDOORS}
# When a scene is, next to the one before it: nothing a picture shows.
CHINESE_WHEN = (r'(?:.*(?:年|月|周|天|日|夜|小时|分钟|会儿)(?:以|之)?[后前]|稍后|随后|片刻后?|同时|同[日夜]|次日|翌日|当[天日晚夜]|第[二三四五六七八九十0-9]+[天日年]'
                r'|[0-9]{2,4}年.*|接上场|续|连续|闪回|回忆|梦境?)')
# The last character of a word for a place, for a heading that says neither when nor whether it is inside: 第二场 厨房, not 第二场 重逢.
CHINESE_PLACE = '室房厅店馆站场街路巷口边头岸滩岛湖河江海山林园院楼屋里内外上下旁道桥城镇村校寺庙殿宫堡塔船舱车厢台库厂田野地原谷洞顶脚门廊间铺吧所堂局区营漠'
CHINESE_NO_PLACE = ('之间', '心里', '眼里', '梦里', '手里', '之下', '之上', '之外')
ENGLISH_TIMES = {
    'day', 'night', 'morning', 'afternoon', 'evening', 'dawn', 'dusk', 'noon', 'midday', 'midnight', 'sunrise', 'sunset', 'twilight',
    'early morning', 'late morning', 'late afternoon', 'late night', 'daybreak', 'magic hour', 'golden hour'}
ENGLISH_WHEN = (r'(?:(?:a |an |the )?(?:[a-z0-9]+ )*(?:later|earlier|after|before)|continuous|same(?: time)?|simultaneous|flashback|dream|present'
                r'|(?:the )?next [a-z]+|[0-9]{4})')

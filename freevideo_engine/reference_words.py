"""What a prompt still says of someone or something a reference already shows. Words on how a person looks stand against the
picture, and words on age or timbre against a recording: the model then follows the words. What neither can show (speaks
slowly, left-handed, afraid of water) is told as the user wrote it.

Only a clause that is plainly about looks is left out; one that is not understood is kept, for the words are the user's. The
card keeps its whole description: pictures are made from it, and someone without a picture is told by it."""
import re

# False: everything is told, as before. The films that decide it are not made yet.
REFERENCE_WINS = False

_CLAUSE = re.compile(r'[,，、;；。！？!?\n]|(?<!\bMr)(?<!\bMs)(?<!\bDr)(?<!\bSt)(?<!\bJr)(?<!\bSr)(?<!\bMrs)(?<!\bProf)(?<!\b[A-Z])\.(?=\s|$)|\s+(?=(?:who|but|and\s+(?:she|he|they|it|speaks|talks|walks|always|never))\b)', re.I)
# "the man who killed his brother" says nothing of looks and means nothing without its head: it stays one clause.
_BARE = re.compile(r'\b((?:the|a|an)\s+(?:man|woman|boy|girl|child|kid|lady|person|one))\s+who\b', re.I)
_LEAD = re.compile(r'^(?:who|but|and)\s+', re.I)
# Seen in no picture: how someone speaks, moves and behaves, who they are to someone else, what was before, and the sayings that
# borrow a word for the face or the eyes. A clause with one of these stays whole.
_UNSEEN = re.compile(
    r'\b(?:speak(?:s|ing)?|talk(?:s|ing|ative)?|says?|whispers?|mumbles?|stutters?|laughs?|walks?|limps?|moves?|gestures?|slow(?:ly)?|quick(?:ly)?|fast|quiet(?:ly)?|loud(?:ly)?|'
    r'left[- ]handed|right[- ]handed|always|never|often|sometimes|habit|likes?|loves?|hates?|afraid|fears?|shy|nervous|calm(?:ly)?|clumsy|polite|rude|proud|stubborn|cheerful|gentle|'
    r'personality|temper(?:ed)?|blind|deaf|barks?|meows?|purrs?|words?|tales?|stor(?:y|ies)|can(?:not|\'t)?|without|works?|worked|lives?|lived|knows?|knew|wants?|believes?|hopes?|owns?|runs?|sells?|saved|killed|lost|left|since|used to|once|former(?:ly)?|began|started|born|grew up|'
    r'daughter|son|mother|father|parents?|mom|mum|dad|sister|brother|twins?|wife|husband|widow(?:er)?|girlfriend|boyfriend|friends?|neighbou?r|colleague|boss|rival|enemy|of (?:two|three|four)|'
    r'(?:short|near|far|long)[- ]?sighted|colou?r[- ]?blind|(?:thick|thin)[- ]skinned|(?:hot|level|cool)[- ]headed|(?:cold|warm|hot)[- ](?:blooded|hearted)|two-faced|black sheep|at heart)\b'
    r'|说话|讲话|语速|慢吞吞|结巴|口头禅|走路|一瘸一拐|跛|左撇子|左手|右手|总是|总爱|从不|经常|喜欢|讨厌|害怕|怕|胆小|害羞|紧张|冷静|沉稳|笨拙|礼貌|骄傲|固执|开朗|温柔|性格|脾气|习惯|失明|耳聋|(?<!可)爱|'
    r'女儿|儿子|妈|爸|母亲|父亲|哥|姐|弟|妹|爷爷|奶奶|外公|外婆|丈夫|妻子|老公|老婆|男友|女友|朋友|同事|邻居|同学|徒弟|师父|老板|对手|仇人|的(?:孩子|小孩)|'
    r'近视|远视|色盲|脸盲|脸皮|脸面|面子|丢脸|变脸|不要脸|眼光|眼界|眼力|眼神|眼高|眼馋|眼红|眼里|心眼|嘴硬|嘴甜|嘴碎|嘴快|嘴毒|胡说|胡闹|胡来|胡思|看不|听不|离不开|从小|小时候|出生|以前|曾|开始|能|会|匠|裁缝|卖|修(?!长|身|饰|剪)', re.I)
_LOOKS = re.compile(
    r"\b(?:man|woman|men|women|boy|girl|kid|child|baby|toddler|teen(?:ager)?|lady|gentleman|male|female|aged?|years?[- ]old|young|old|elderly|middle-aged|"
    r"(?:twen|thir|for|fif|six|seven|eigh|nine)ties|tall|short|slim|slender|thin|fat|chubby|stocky|muscular|build|height|physique(?!\s+(?:train|coach|compet))|petite|plump(?!\s+up)|curvy(?!\s+(?:\w+\s+)?(?:roads?|streets?|paths?|lines?))|busty|heavyset|(?:heavily|slightly|powerfully) built|(?:thick|thin|slim|narrow) waist|skinny|lanky|obese|overweight|well-built|hourglass|flat[- ]chest(?:ed)?|(?<!\bon )(?:broad|narrow|wide)[- ](?:shoulder(?:s|ed)?|hips?|hipped|waist)|"
    r"hair(?:ed)?|bangs|fringe|ponytail|bun|braid(?:s|ed)?|curls?|curly|bald|bob|beard(?:ed)?|moustache|mustache|stubble|clean-shaven|face|faced|eyes?|eyed|eyebrows?|freckle[sd]?|skin(?:ned)?|"
    r"nose|lips?|ears?|scar|mole|glasses|sunglasses|earrings?|necklace|wear(?:s|ing)?|wore|dressed|clad|clothes|clothing|outfit|costume|"
    r"coat|raincoat|jacket|blazer|hoodie|sweater|cardigan|shirt|t-shirt|blouse|vest|dress|skirt|gown|suit|uniform|overalls|trousers|pants|jeans|shorts|shoes|sneakers|boots|heels|scarf|hat|cap|tie|gloves|belt|bag|backpack|"
    r"fur|furry|feathers?|tail|paws?|stripe[sd]?|spots?|spotted|(?:black|white|gr[ae]y|red|orange|yellow|green|blue|purple|pink|brown|beige|blond[e]?|silver|gold(?:en)?|navy)(?!\s+(?-i:[A-Z])))\b"
    r"|[男女](?:人|子|孩|生|士|性|童|的|$)|老人|老头|老太|小孩|孩子|儿童|少年|青年|中年|老年|岁(?!月)|高个|矮个|个子|身材|身形|体型(?!教练|管理|训练)|体格(?!检查|测试)|身高|瘦|胖|壮|苗条|(?<!羽翼)丰满(?!的?(?:想象|故事|人物|形象|内容))|娇小|平胸|胸部[很较偏]?(?:大|小|平|丰满)|[宽窄]肩|肩膀[很较]?[宽窄]|细腰|腰[很较]?[细粗]|粗腰|大肚子|啤酒肚|溜肩|胯[很较]?[宽窄]|腿[很较]?[长短]|虎背熊腰|"
    r"头发|白发|黑发|金发|红发|发型|短发|长发|卷发|直发|马尾|刘海|辫|光头|[圆方长尖瘦胖小大子蛋红]脸|脸[型上颊蛋庞圆方长尖小大]|眼[睛眸镜角袋皮大小]|[大小圆细凤花独蓝绿黑褐]眼|眉毛|[浓粗细剑柳]眉|胡[子须茬]|[腮字小]胡|雀斑|皮肤|肤色|嘴唇|鼻(?!音)|耳环|疤|痣|"
    r"(?<![看说拆揭戳贯])穿(?!越|帮|透|梭|插|过|针)|戴(?:着|了|一|副|顶|眼镜|墨镜|帽|口罩|围巾|手套|手表|项链|耳|戒|头|面具|领带|红|黑|白)|风衣|外套|大衣|夹克|西装|衬衫|衫|T恤|毛衣|卫衣|马甲|旗袍|校服|制服|裙|裤|鞋(?!匠|店|厂)|靴|袜|帽|围巾|领带|背包|书包|手套|毛色|皮毛|尾巴|条纹|斑点|[黑白灰红橙黄绿蓝紫粉棕褐金银米]色(?!幽默)", re.I)
# A recording gives these: whose voice it sounds like. How fast or how softly the lines are said is still told.
_VOICE = re.compile(r'\bvoiced?\b|\baccent\b|声音|嗓音|嗓子|声线|音色|口音', re.I)
_PACE = re.compile(r'\b(?:slow(?:ly)?|quick(?:ly)?|fast|quiet(?:ly)?|loud(?:ly)?|whisper(?:s|ing)?|pauses?|stutters?)\b|语速|慢|快|轻声|小声|大声|停顿|结巴', re.I)
# A place or a thing. Its size, age, colour, stuff, shape and light are in the picture. What it is for, whose it was, what it
# does and what is heard there are not: a key that opens the cellar, a watch that runs five minutes late.
_SEEN = re.compile(
    r"\b(?:small|little|tiny|large|big|huge|tall|long|short|wide|narrow|old|new|modern|ancient|antique|vintage|cozy|cosy|round|square|oval|thin|thick|wooden|wood|metal|iron|steel|brass|copper|bronze|"
    r"leather|glass|stone|brick|marble|plastic|paper|cloth|velvet|silk|rusty|worn|dusty|shiny|polished|cracked|bright|dim|dark|sunlit|lit|lamps?|lights?|neon|walls?|floors?|windows?|shel(?:f|ves)|"
    r"(?:black|white|gr[ae]y|red|orange|yellow|green|blue|purple|pink|brown|beige|silver|gold(?:en)?|navy)(?!\s+(?-i:[A-Z])))\b"
    r"|[大小长短高矮宽窄圆方扁新旧老古破厚薄][的式]?|木|铁|铜|皮质|皮革|玻璃|石|砖|塑料|生锈|破旧|复古|现代|明亮|昏暗|灯|墙|窗|书架|[黑白灰红橙黄绿蓝紫粉棕褐金银米]色", re.I)
_ABOUT = re.compile(
    r"\b(?:opens?|unlocks?|locks?|hides?|hidden|secret|holds?|contains?|inside|belong(?:s|ed)?|owned|owner|left|given|gift|inherited|stolen|found|lost|made (?:by|for|from)|used|from|for|where|which|that|"
    r"always|never|often|sometimes|only|can(?:not|'t)?|runs?|works?|broken|stopped|late|early|slow(?:ly)?|fast|minutes?|hours?|once|was|were|since|haunted|cursed|magic(?:al)?|dangerous|closed|"
    r"(?:grand)?(?:father|mother)|dad|mom|mum|wife|husband|sister|brother|his|her|their|whose)\b"
    r"|能|会|可以|打开|锁|藏|秘密|里面|装着|留下|留给|送|属于|主人|偷|捡|丢|用来|用于|总是|从不|经常|只有|才|坏|停|慢|快|分钟|小时|曾|以前|传说|闹鬼|诅咒|魔法|危险|关门|爷爷|奶奶|爸|妈|哥|姐|弟|妹|妻|丈夫|他|她", re.I)
_HEARD = re.compile(r'\b(?:sounds?|noises?|noisy|quiet|silent|echo(?:es|ing)?|hums?|humming|music|smells?|wind[sy]?|ticks?|ticking|rings?|creaks?)\b|声|安静|嘈杂|吵|回音|音乐|气味|刮风|微风|大风', re.I)


def clauses(description):
    whole = _BARE.sub('\\1\0who', description or '')
    return [each.replace('\0', ' ') for each in (_LEAD.sub('', part.strip()).strip() for part in _CLAUSE.split(whole)) if each]


def told(description, *, kind='character', shown=True, heard=False):
    """The words of a card's description a prompt says beside its references. `shown`: a picture of it goes along; `heard`: a
    recording of the person's voice does."""
    text = (description or '').strip()
    if not REFERENCE_WINS or not text or not (shown or heard):
        return text
    kept = []
    for each in clauses(text):
        if kind != 'character':
            if shown and _SEEN.search(each) and not _HEARD.search(each) and not _ABOUT.search(each):
                continue
        else:
            voice = _VOICE.search(each)
            if heard and voice and not _PACE.search(each) and (shown or not _LOOKS.search(each)):       # without a picture the looks are told
                continue
            if shown and not voice and _LOOKS.search(each) and not _UNSEEN.search(each):
                continue
        kept.append(each)
    if len(kept) == len(clauses(text)):
        return text
    return ('，' if re.search(r'[\u3400-\u9fff]', text) else ', ').join(kept)

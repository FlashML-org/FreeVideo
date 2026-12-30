"""After a character of a prompt was changed for another: the words that still say how the first one looked.

A reference picture does not win against words on hair, beard, age or clothes, so what is left of the old character shows in the
video. The page marks these words and offers to take them out; nothing is taken out without that.

Better to miss some than to mark a word that means something else. What counts is the old character's own description: only words
that name the same thing as it does are marked ("silver bob", "络腮胡"), never somebody else's looks or what this shot is about.
A stretch that can go as a whole goes as a whole; where the sentence needs the noun, only what is said of it does ("her green eyes
narrow" -> "her eyes narrow"). Without a description only words right beside the "@name" count, where every one of them is
known here to say how a person looks."""
import re
from functools import lru_cache

from .agent.cast_mention import mention_ranges

MAX_TEXT = 20_000
LONGEST = 240       # characters of one clause; a longer one is not a few words on somebody's looks


def _set(words):
    return frozenset(words.split())


# English, word by word (a hyphen parts words too: "shoulder-length", "green-eyed").
_JOIN = _set('a an the his her their its one two with and in of about around wearing dressed has having')
_PLAIN = _set('black white grey gray red orange yellow green blue purple pink brown beige blonde blond silver gold golden navy auburn ginger dark light pale bright deep '
              'short long medium shoulder waist chin length big large small little tiny round square narrow wide thin thick bushy curly wavy straight messy neat tidy sleek '
              'loose low high tight trimmed cropped tied braided plain striped checked checkered plaid floral knitted knit woollen woolen wool cotton linen denim leather '
              'silk velvet corduroy tweed satin lace very slightly rather fairly late early mid years year pair full matching old-fashioned vintage worn faded oversized '
              'chef sailor business school baseball running boiler flannel trench bomber turtleneck hooded sleeveless boyish girlish handsome beautiful pretty attractive cute rugged weathered')
_TRAIT = _set('hair haired bun braid braids ponytail ponytails pigtails curls bangs fringe mohawk afro dreadlocks beard bearded moustache mustache goatee stubble shaven bald '
              'balding brunette redhead eyes eyed eyebrows freckles freckled skin skinned scar wrinkles wrinkled dimples cheekbones face faced nose lips '
              'slim slender skinny chubby stocky muscular petite plump tall overweight build young old elderly aged teenage teens twenties thirties forties fifties '
              'sixties seventies eighties nineties heavyset lanky burly broad shouldered shoulders bob spiky frizzy sideburns tattoo tattoos tattooed braces dyed bleached fur furry tail paws whiskers')
_PERSON = _set('man woman boy girl lady gentleman person guy child kid teenager toddler male female')
_WORN = _set('coat overcoat raincoat jacket blazer hoodie sweater jumper cardigan shirt t-shirt tshirt blouse vest waistcoat dress skirt gown suit uniform overalls '
             'trousers pants jeans shorts leggings shoes sneakers boots heels sandals scarf hat cap beanie beret tie gloves belt glasses sunglasses spectacles '
             'earrings necklace apron robe kimono cloak cape backpack top')
_NEXT = re.compile(r'(?:[a-z]{2,}(?:s|ing|ed)|sat|stood|ran|went|came|held|took|is|was|and|then)$', re.I)       # what goes on after the looks: "... walks in"
_KEEPS = re.compile(r'\s*(?:who|whose|which|with|in|a|an|the|now|still)\b', re.I)
_WORD = re.compile(r"[A-Za-z]+(?:'[a-z]+)?|\d+s?|[^\sA-Za-z\d]")

# Chinese, piece by piece.
_ZH = dict(
    join=_set('一个 一位 一名 一只 一头 一双 一张 一身 一件 一条 一顶 一副 一脸 一对 一把 是 是个 有 有着 留着 长着 穿着 身穿 身着 穿 戴着 头戴 戴 扎着 梳着 披着 系着 围着 蓄着 的 和 与 、 以及 很 非常 略 微 约 大约 左右'),
    plain=_set('黑 白 灰 红 橙 黄 绿 蓝 紫 粉 棕 褐 金 银 米 黑色 白色 灰色 红色 橙色 黄色 绿色 蓝色 紫色 粉色 粉红 棕色 褐色 金色 银色 米色 驼色 藏青 藏青色 深色 浅色 深 浅 花白 乌黑 '
               '长 长长 短 短短 大 大大 小 小小 圆 圆圆 方 尖 细 粗 厚 薄 高 矮 卷 直 浓密 浓 稀疏 蓬松 凌乱 整齐 齐肩 及腰 披肩 旧 破旧 新 宽松 紧身 针织 牛仔 皮 羊毛 棉 亚麻 灯芯绒 丝绸 格子 条纹 碎花 连帽 圆框 方框 黑框 漂亮 美丽 英俊 帅气 可爱 清秀 俊朗'),
    trait=_set('头发 长发 短发 白发 黑发 金发 红发 银发 灰发 粉发 卷发 直发 马尾 马尾辫 双马尾 辫子 麻花辫 丸子头 刘海 光头 寸头 平头 胡子 胡须 胡茬 络腮胡 八字胡 山羊胡 白胡子 大胡子 眼睛 蓝眼睛 眉毛 雀斑 皮肤 脸 圆脸 '
               '鼻子 嘴唇 疤 伤疤 痣 酒窝 皱纹 身材 个子 高个子 高个 矮个子 矮个 瘦 瘦瘦 胖 胖胖 微胖 瘦高 瘦小 魁梧 高大 苗条 娇小 壮实 白发苍苍 满头白发 年轻 年迈 中年 老年 尾巴 皮毛 毛 毛发 耳朵'),
    person=_set('男人 女人 男孩 女孩 男子 女子 男性 女性 男生 女生 老人 老头 老太太 老爷爷 老奶奶 少年 少女 青年 小男孩 小女孩 姑娘 小姑娘 小伙子 孩子 小孩 男孩子 女孩子'),
    worn=_set('衣服 风衣 外套 大衣 夹克 皮夹克 西装 衬衫 白衬衫 T恤 毛衣 卫衣 马甲 旗袍 校服 制服 裙子 红裙 白裙 长裙 短裙 连衣裙 裤子 长裤 短裤 牛仔裤 鞋 鞋子 皮鞋 运动鞋 靴子 帽子 棒球帽 草帽 围巾 领带 眼镜 墨镜 手套 背包 耳环 项链 围裙 雨衣 斗篷 长袍'))
_ZH_KIND = {word: kind for kind, words in _ZH.items() for word in words}
_ZH_LONGEST = max(map(len, _ZH_KIND))
_AGE = re.compile(r'(?:\d{1,3}|[一二三四五六七八九十两]{1,3})(?:多|来|几)?岁')
_ZH_OPENS = re.compile(r'(?:是|有|留着|长着|穿|身穿|身着|戴|头戴|扎着|梳着|披着|系着|围着|蓄着)')
_STOPS = re.compile(r'[,.;:!?()\n，。；：！？（）]')
_QUOTED = re.compile(r'<d>[^<]{0,1000}</d>|"[^"\n]{0,500}"|“[^”\n]{0,500}”|「[^」\n]{0,500}」|『[^』\n]{0,500}』')


# What everybody has: the word alone says nothing of how somebody looks, and stays where a sentence goes on with it.
_COMMON = _set('hair eyes eyed haired face faced skin skinned nose lips tail fur furry paws ears head build beard clothes hat cap coat dress shirt jacket shoes boots glasses body neck '
               'shoulders hands man woman boy girl child person male female guy kid')
_ZH_COMMON = _set('头发 眼睛 脸 皮肤 身材 个子 尾巴 耳朵 毛 毛发 皮毛 鼻子 嘴唇 胡子 眉毛 衣服 外套 裙子 裤子 鞋子 鞋 帽子 眼镜 男人 女人 男孩 女孩 男子 女子 孩子 小孩 老人 少年 少女 女生 男生')
_ZH_SEEN = re.compile('[发胡须眼脸肤疤镜衣衫裙裤帽鞋靴袍装辫髻髯眉鼻耳尾毛斑痣牙胖瘦高矮壮簪肚色刘鬓巾服袄甲]|马尾|光头|寸头|平头|地中海|魁梧|苗条|娇小|黝黑|白皙|年轻|岁')
_ZH_COLOUR = re.compile('[黑白灰红橙黄绿蓝紫粉棕褐金银米]')
_ZH_MORE = dict(join=_set('那头 那双 那张 那条 那身 那副 那道 那件 这头 这身 两颗 一颗 一道 一缕 一撮 一圈 几颗 满脸 满头 通体 浑身 顶着 挺着 有一头 有一双 有一道 他的 她的 它的 他那 她那 它那 他 她 它 还 又 也 都'),
                plain=_set('左 右 左脸 右脸 左耳 右耳 及腰 及肩 齐耳 齐腰 一样 似的'))


def _own(was):
    """What the description says of looks: {its words} in English, {its pieces} in Chinese."""
    was = (was or '').lower()[:1000]
    if not was.strip():
        return None
    words, pieces = set(), set()
    for part in re.split(r'[,，、;；。.!！?？\n()（）]|\band\b|\bwith\b|和|的(?=.)', was):
        part = part.strip()
        if re.search(r'[\u3400-\u9fff]', part):
            part = re.sub(r'\s+|^(?:留着|扎着|戴着|穿着|长着|有着|身穿|留|扎|戴|穿|有|是)', '', part)[:24]
            if _ZH_SEEN.search(part):
                pieces.update(part[a:b] for a in range(len(part)) for b in range(a + 2, min(len(part), a + 12) + 1) if _ZH_SEEN.search(part[a:b]) or _ZH_COLOUR.search(part[a:b]))
        else:
            found = [word for word in re.findall(r"[a-z]+|\d+", part) if word not in _JOIN and len(word) > 1]
            if any(word in _TRAIT or word in _WORN or word in _PLAIN for word in found) or 'tattoo' in part or 'shoulder' in part:
                words.update(_stem(word) for word in found)
    return frozenset(words), frozenset(pieces)


def _stem(word):
    for end in ('ed', 'es', 's'):
        if word.endswith(end) and len(word) - len(end) >= 3:
            word = word[:-len(end)]
            break
    return word.rstrip('e')


def _named_there(read):
    """Whether what was read names something the description does, and more of it than what everybody has."""
    said = read.get('said') or ()
    return any(kind == 'thing' for kind in said) or 'common' in said and 'how' in said


@lru_cache(maxsize=2048)
def _read(clause, own=None):
    """{kinds} where every word of a clause is known here and the last one is something to be seen, else None. `own`: the words of
    the old description, known too; `said` tells which of those the clause has."""
    if len(clause) > LONGEST:
        return None
    if re.search(r'[\u3400-\u9fff]', clause):
        return _read_zh(clause, own[1] if own else frozenset())
    words, said = own[0] if own else frozenset(), set()
    kinds, last = set(), None
    for word in _WORD.findall(clause.replace('-', ' ').replace('t shirt', 'tshirt').replace('T shirt', 'tshirt')):
        low = word.lower()
        kind = ('trait' if low in _TRAIT or re.fullmatch(r'\d0s', low) else 'person' if low in _PERSON else 'worn' if low in _WORN else 'plain' if low in _PLAIN or low.isdigit()
                else 'join' if low in _JOIN or low == ',' else 'trait' if low == 'head' and re.search(r'\b(?:shaved|bald)\b', clause, re.I) else 'plain' if low == 'shaved' else None)
        if _stem(low) in words and low not in _JOIN:
            said.add('common' if low in _COMMON else 'how' if kind == 'plain' else 'thing')
            kind = kind or 'trait'
        if kind is None:
            return None
        kinds.add(kind)
        last = kind
    return dict(kinds=kinds, said=said) if last in ('trait', 'person', 'worn') else None


def _read_zh(clause, pieces):
    # Every way to cut it into known pieces, as {place: {(kinds, last kind, said)}}: "长发" is one piece, and "长" + "发" none.
    # Only what is told apart below is kept of a way, so that there are never more than a few hundred at a place: "白衬衫" can be
    # cut in two ways, and a list of the pieces would double with each of them.
    clause = re.sub(r'\s+', '', clause)
    at = {0: {(frozenset(), None, frozenset())}}
    for start in range(len(clause)):
        states = at.pop(start, None)
        if not states:
            continue
        steps = []
        for size in range(1, min(12, len(clause) - start) + 1):
            piece = clause[start:start + size]
            kind = _ZH_KIND.get(piece) or next((kind for kind, words in _ZH_MORE.items() if piece in words), None)
            if piece in pieces:
                seen = _ZH_SEEN.search(piece.replace('色', ''))
                look = 'common' if piece in _ZH_COMMON else 'thing' if seen else 'how'
                steps.append((size, kind or ('plain' if look == 'how' else 'trait'), look))
            elif kind:
                steps.append((size, kind, None))
        age = _AGE.match(clause, start)
        if age:
            steps.append((age.end() - start, 'trait', None))
        for size, kind, look in steps:
            at.setdefault(start + size, set()).update((kinds | {kind}, kind, said | {look} if look else said)
                                                      for kinds, _last, said in states)
    good = [state for state in at.get(len(clause), ()) if state[1] in ('trait', 'person', 'worn')]
    if not good:
        return None
    kinds, _last, said = max(good, key=lambda state: ('thing' in state[2], len(state[2]), 'trait' in state[0], sorted(state[0]), sorted(state[2])))
    return dict(kinds=set(kinds), said=set(said))


def _counts(reads, was):
    """Whether what was read says how the old character looked: named by the description where there is one."""
    if was:
        return any(map(_named_there, reads))
    kinds = set().union(*(read['kinds'] for read in reads))
    if 'trait' in kinds or 'person' in kinds and kinds & {'plain', 'join'}:
        return True
    return False         # clothes alone may be what the shot is about


def _clause_end(text, at):
    """(where the clause that starts at `at` ends, the match of what ends it or None); never further than a clause that is read."""
    most = min(len(text), at + LONGEST + 2)
    stop = _STOPS.search(text, at, most)
    return (stop.start() if stop else most), stop


def _after(text, at, was):
    """The words behind a mention that ends at `at`: (start, end) or None."""
    opened = re.compile(r'\s*([,，(（])\s*').match(text, at)
    if opened and opened[1] in '(（':
        shut = re.compile(r'[)）]').search(text, opened.end(), opened.end() + LONGEST)
        if not shut:
            return None
        reads = [_read(part.strip(), was) for part in re.split(r'[,，]', text[opened.end():shut.start()])]
        return (at, shut.end()) if all(reads) and _counts(reads, was) else None
    if opened:
        chinese = opened[1] == '，'
        reads, place, end = [], opened.end(), None
        while True:
            last, stop = _clause_end(text, place)
            clause = text[place:last]
            read = _read(clause.strip(), was) if clause.strip() else None
            if not read:
                break
            reads.append(read)
            end = place + len(clause.rstrip())
            if not stop or stop[0] not in ',，':
                break
            place = stop.end()
        # Several people one after another are a list: "@Ann, an old man, a tall boy and ..."
        if not reads or sum('person' in read['kinds'] for read in reads) > 1 or re.match(r'\s*[,，]?\s*(?:and\b|和|与|跟|以及|、)', text[end:]) or not _counts(reads, was):
            return None
        rest = re.match(r'\s*,', text[end:])
        if rest and not chinese and not _KEEPS.match(text, end + rest.end()):
            end += rest.end()
        return at, end
    chinese = re.compile(r'\s*(?=[\u3400-\u9fff])').match(text, at)
    if chinese and (was or _ZH_OPENS.match(text, at)):
        end, stop = _clause_end(text, at)
        if was and not (stop and stop[0] in ',，'):
            return None         # "@小狐留着长发。" would be left with nothing to say
        read = _read(text[at:end].strip(), was)
        if not read or not _counts([read], was):
            return None
        return (chinese.end(), stop.end()) if stop and stop[0] in ',，' else (at, end)
    # "@Ann with long red hair walks in": up to the word that goes on.
    opens = re.compile(r'\s+(?:with|in|wearing)\s', re.I).match(text, at)
    if not opens:
        return None
    words = list(_WORD.finditer(text, at, _clause_end(text, at)[0]))[:40]
    best = None
    for index, word in enumerate(words):
        goes_on = words[index + 1] if index + 1 < len(words) else None
        if goes_on is None or _NEXT.match(goes_on[0]) and goes_on[0].lower() not in _TRAIT | _WORN | _PLAIN:
            read = _read(text[at:word.end()].strip(), was)
            if read and _counts([read], was) and not (goes_on is not None and goes_on[0].lower() == 'and' and _read(text[goes_on.end():goes_on.end() + 1])):
                best = at, word.end()
    return best


def _before(text, at, was):
    """The words in front of a mention that starts at `at`: "a bald, bearded @Ann", "白发苍苍的@小狐"."""
    if text[at - 1:at] == '的':
        start = max([found.end() for found in _STOPS.finditer(text, max(0, at - LONGEST), at)] or [0 if at <= LONGEST else at])
        while start < at and text[start].isspace():
            start += 1
        read = _read(text[start:at - 1], was) if start < at - 1 else None
        return (start, at) if read and 'person' not in read['kinds'] and _counts([read], was) else None
    start, trait = at, False
    for word in reversed(list(re.finditer(r'[A-Za-z]+(?:-[A-Za-z]+)*,?\s+', text[max(0, at - 120):at]))):
        place = max(0, at - 120) + word.start()
        parts = re.sub(r'[,\s]', '', word[0]).lower().split('-')
        if place + len(word[0]) != start:
            break
        if parts in (['the'], ['a'], ['an']):
            start = place if trait else start
            break
        mine = was and any(_stem(part) in was[0] for part in parts)
        if not all(part in _PLAIN or part in _TRAIT or was and _stem(part) in was[0] for part in parts):
            break
        start, trait = place, trait or (mine if was else any(part in _TRAIT for part in parts))
    return (start, at) if trait else None


_THEIRS = re.compile(r"\b(?:his|her|its|their)\s+", re.I)
_WITH_THEIRS = re.compile(r'\s+(?:in|with|wearing)\s+(?:his|her|its|their)\s', re.I)
_ZH_NOUN = re.compile('|'.join(sorted(_ZH_COMMON - _set('男人 女人 男孩 女孩 男子 女子 孩子 小孩 老人 少年 少女 女生 男生'), key=len, reverse=True)))


def _elsewhere(text, start, end, name, was):
    """The stretches of a clause [start, end) further on in what is told of the person."""
    content = start
    while content < end and text[content].isspace():
        content += 1
    if text.startswith(name, content):          # called by the name alone
        content += len(name)
    clause = text[content:end].rstrip()
    end = content + len(clause)
    if not clause:
        return
    before, behind = text[:start].rstrip()[-1:], re.compile(r'\s*[,，]').match(text, end)
    chinese = bool(re.search(r'[\u3400-\u9fff]', clause))
    read = _read(clause.strip(), was)
    if read and _counts([read], was):
        # A clause of its own goes with the comma in front of it, else with the one behind it.
        if before and before in ',，' and not text[start:content].strip():
            yield len(text[:start].rstrip()) - 1, end
        elif behind and chinese and before not in ('(', '（'):
            yield content, behind.end()
        return
    if before in ('(', '（'):
        return
    if chinese:
        for noun in _ZH_NOUN.finditer(clause):          # "粉色的头发在霓虹下格外显眼": the hair stays, its colour goes
            stop = noun.start() - (clause[noun.start() - 1:noun.start()] == '的')
            for size in range(min(8, stop), 1, -1):
                how = clause[stop - size:stop]
                if how in was[1] and _ZH_COLOUR.search(how) and (noun[0] in ''.join(was[1]) or noun[0][-1] in ''.join(was[1])):
                    yield content + stop - size, content + noun.start()
                    break
        for size in range(min(12, len(clause) - 2), 1, -1):         # "红色连衣裙的裙摆一荡一荡"
            if clause[size] == '的' and (read := _read(clause[:size], was)) and 'worn' in read['kinds'] and 'thing' in read['said'] and clause[0] != '是' and not clause[size + 1:].startswith(tuple(_ZH_COMMON)):
                yield content, content + size + 1
                break
        return
    worn = _WITH_THEIRS.search(clause)
    if worn and not re.search(r'\band$', clause[:worn.start()]):                                            # "... in his yellow raincoat"
        read = _read(clause[worn.start():].strip(), was)
        if read and _counts([read], was):
            yield content + worn.start(), end
            return
    for owner in _THEIRS.finditer(clause):              # "her green eyes narrow"
        words, mine = list(_WORD.finditer(clause, owner.end()))[:6], False
        for index, word in enumerate(words):
            low = word[0].lower()
            if low in _COMMON and low not in _PERSON:
                if mine and index and _stem(low) in was[0]:
                    yield content + owner.end(), content + word.start()
                break
            mine = mine or _stem(low) in was[0]
            if not (low in _PLAIN or _stem(low) in was[0] or word[0] == '-'):
                break


def _told_of(text, name, spoken):
    """The clauses that go on about the person: from each "@name" to the end of the next sentence, or to somebody else's name."""
    marks = [found.start() for found in re.finditer('@', text)]
    for start, end, _name in mention_ranges(text, [name]):
        if any(a <= start < b for a, b in spoken):
            continue
        until = min([mark for mark in marks if mark >= end] or [len(text)])
        place, sentences = end, 0
        while place < until and sentences < 2:
            last, stop = _clause_end(text, place)
            if last > until or not stop and last < len(text):
                break
            if place > end and not any(a < last and place < b for a, b in spoken):
                yield place, last
            elif place == end:
                yield place, last
            if not stop:
                break
            sentences += stop[0] in '.。!！?？\n'
            place = stop.end()


def _left_alone(text, start, end, name):
    """Whether what stays reads as something cut off: a sentence of which one clause about the same thing is left ("发尾微微内扣。"), or a
    word or two between commas behind the name ("@Ann, still, falls asleep")."""
    if text[start:end].strip()[:1] not in tuple(',，') and text[start:end].strip()[-1:] not in tuple(',，'):
        return False            # words out of the middle of a clause
    low = max([found.end() for found in re.compile(r'[.!?。！？\n]').finditer(text, max(0, start - LONGEST), start)] or [max(0, start - LONGEST)])
    found = re.compile(r'[.!?。！？\n]').search(text, end, end + LONGEST)
    high = found.start() if found else min(len(text), end + LONGEST)
    left = [part.strip() for part in re.split('[,，]', text[low:start] + ',' + text[end:high]) if part.strip(' ,，')]
    if '@' + name not in text[low:high]:
        return len(left) == 1
    behind = re.compile(r'\s*,?\s*([A-Za-z]+(?: [A-Za-z]+)?)\s*,').match(text, end)
    return bool(behind and text[low:start].rstrip(' ,').endswith('@' + name))


def find(text, name, was=''):
    """[(start, end)] in `text`: words that say how the character looked who is "@name" now. `was`: the old description."""
    if not text or not name or len(text) > MAX_TEXT:
        return []
    try:
        return _find(text, name, was)
    finally:
        _read.cache_clear()         # what was read of somebody's words is kept for this one answer only


def _find(text, name, was):
    own, spoken = _own(was), [(found.start(), found.end()) for found in _QUOTED.finditer(text)]
    spans = []
    for start, end, _name in mention_ranges(text, [name]):
        if any(a <= start < b for a, b in spoken):
            continue
        spans += [_before(text, start, own), _after(text, end, own)]
        if own:         # "Wearing round glasses and a red scarf, @Ben reads aloud"
            front = re.compile(r'(?:^|[.!?\n]\s*)([^,.;:!?\n]{3,200}),\s*$').search(text[max(0, start - 240):start])
            read = _read(front[1].strip(), own) if front and re.match(r'[A-Za-z]', front[1]) else None
            if read and _counts([read], own):
                spans.append((max(0, start - 240) + front.start(1), start))
    if own:
        for start, end in _told_of(text, name, spoken):
            spans += _elsewhere(text, start, end, name, own)
    found = []
    for span in sorted((span for span in spans if span and span[0] < span[1] and not (own and _left_alone(text, *span, name))), key=lambda span: (span[0], -span[1])):
        if not found or span[0] >= found[-1][1]:
            found.append(span)
    return found


def without(text, spans):
    """The text with these words taken out."""
    result, at = [], 0
    for start, end in spans:
        result.append(text[at:start])
        at = end
    return ''.join(result) + text[at:]


def register(server=None):
    """POST /freevideo/canvas/v1/looks {text, name, was?} -> {spans: [[start, end]], without}: places as the page counts them
    (UTF-16). Reads what it is given and keeps nothing."""
    if server is None:
        from . import host
        server = host.server()
    canvases = getattr(server, '_freevideo_canvas', None)
    if canvases is None:
        return
    from .canvas_routes import PREFIX
    from .canvas_store import CanvasError

    async def looks(request, body):
        import asyncio
        text, name, was = body.get('text'), body.get('name'), body.get('was', '')
        if set(body) - {'text', 'name', 'was'} or not all(isinstance(value, str) for value in (text, name, was)):
            raise CanvasError('invalid', 'text, name and was as strings')
        spans = await asyncio.to_thread(find, text, name, was[:MAX_TEXT])
        units = lambda place: len(text[:place].encode('utf-16-le', 'surrogatepass')) // 2
        return canvases.reply(dict(spans=[[units(start), units(end)] for start, end in spans], without=without(text, spans)))
    canvases.routes.post(PREFIX + '/looks')(canvases.guarded(True)(looks))

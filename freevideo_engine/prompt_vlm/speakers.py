"""Who says each quoted line of a scene, as far as the scene's own words tell. Read only to number the lines a rewrite left out:
a line whose speaker is not plain gets no number, as a wrong one gives a person's words to somebody else."""
import re

from .rules import CJK_SPEECH, CJK_STRONG, SAID_VERBS, continued, plain, spoken_quotes

# A subject at the start of a clause. What is not on these lists is simply not known: 李雷说 may as well be 终于说.
CJK_NOUNS = (
    '男人|女人|老人|男孩|女孩|男生|女生|男子|女子|男声|女声|老头|老太太|孩子|小孩|少年|少女|妈妈|母亲|爸爸|父亲|奶奶|爷爷|外婆|外公|儿子|女儿|孙子|孙女|家属|'
    '哥哥|弟弟|姐姐|妹妹|丈夫|妻子|朋友|同事|同学|老师|学生|师傅|徒弟|老板|店主|店员|顾客|客人|服务员|医生|护士|病人|警察|侦探|司机|乘客|船长|水手|'
    '士兵|将军|国王|王后|公主|王子|骑士|教练|队员|选手|画家|厨师|记者|主持人|经理|裁判|法官|律师|农夫|渔夫|猎人|商人|摊主|邻居|旁白|先生|太太|小姐|机器人')
# Up to four characters may describe the person (黑衣男子, 年轻的女人); 对老师说 and 看着老师 are about somebody spoken to.
CJK_PERSON = re.compile(
    r'(?P<other>另外?)?(?P<one>[一这那]|两)?(?:个|名|位)?(?P<who>[甲乙丙丁](?![\u4e00-\u9fff]{0,2}[班组队])|[他她它]们?的?(?:%s)|'
    r'(?:[^\W他她它我你您说喊问答笑看走坐站拿把对向跟和给朝被让叫与冲指着了过望盯拉扶抱递陪帮替为请等找在从\d_a-zA-Z]){0,4}?(?:的)?(?:%s)|'
    # 小明, 小狗, 阿强; not 小声说, 小镇上.
    r'(?:小(?![声心步跑时镇屋雨雪店巷路桥船车岛河溪城村院区学])|阿)[\u4e00-\u9fff])' % (CJK_NOUNS, CJK_NOUNS))
CJK_BARE = re.compile(r'(?P<other>另外?)?一(?:个|名|位)人?|对方')     # 一个笑着说…另一个摇头
# 她姑姑说 is not she.
CJK_PRONOUN = re.compile(r'[他她它](?:们|俩)?(?!的|们|[姑姨舅叔婶伯嫂侄姥祖表堂邻]|助手|上司|搭档|队友|伙伴|同伴|徒)')
CJK_AGAIN = re.compile(r'(?:随后|然后)?(?:又|再|接着|继续)')
# Nobody new in it: 顿了顿，又补了一句. Any other clause that names nobody known may name somebody not on the lists.
CJK_PAUSE = re.compile(r'(?:停?顿?了?[顿停]|沉默|片刻|过了|想了|笑了|叹了)[^，]{0,4}$')
CJK_JOIN = re.compile(r'(?:然后|随后|接着|这时|此时|突然|忽然|于是|只见|但|而)[，,]?')
EN_NOUN = (r'(?:\w*(?:man|woman|boy|girl|mother|father|mom|dad|son|daughter|brother|sister|friend|child|kid|lady|gentleman|husband|wife|uncle|aunt|'
           r'nurse|mechanic|coach|chef|cook|guard|pilot|captain|king|queen|prince|princess|knight|boss|clerk|thief|judge|student|patient|parent|person|voice|robot)'
           r'|\w{2,}(?:er|or|ist|ian|eer))')
EN_PERSON = re.compile(r'(?P<det>the other|another|the|an?|one|his|her|their|my|our)\s+(?P<who>(?:(?!and\b|of\b|who\b|in\b|on\b|at\b|to\b)[\w\'-]+\s+){0,2}?%s)\b'
                       % EN_NOUN, re.I)
EN_BARE = re.compile(r'(?P<det>the other|another|one)(?: one)?(?=\s+\w)', re.I)
EN_NAME = re.compile(r'(?!(?:He|She|They|It|We|You|The|An?|And|But|Then|Now|So|One|Another|Someone|Nobody|Everyone|This|That)\b|\w+ly\b)'
                     r'(?P<who>[A-Z][\w\'-]+)(?=(?:\s+\w+ly)?\s+(?:%s)\b|\s*$)' % SAID_VERBS)
EN_PRONOUN = re.compile(r'(?:he|she|they)\b', re.I)
EN_AGAIN = re.compile(r'(?:adds?|added|continues?|continued|goes on|went on)\b', re.I)
EN_JOIN = re.compile(r'(?:(?:and|but|then|now|so|suddenly|finally)\b[\s,]*)+', re.I)
STOP = re.compile(r'[.!?。！？\n]')
SAID_AFTER = re.compile(r'[\s,，]*(?:(?:%s)\s+(?P<last>(?:the |an? )?[\w\'-]+(?: [\w\'-]+)?)|(?P<first>[^.!?。！？\n]{1,40}?)(?:%s|\b(?:%s)\b))'
                        % (SAID_VERBS, '|'.join(map(re.escape, CJK_SPEECH + CJK_STRONG)), SAID_VERBS), re.I)


def subject(clause):
    """('is', words, kind) of the person a clause opens with; None when it opens with nobody known."""
    clause = clause.strip(' \t\u3000:：')
    clause = EN_JOIN.sub('', CJK_JOIN.sub('', clause, count=1), count=1).strip()
    for kind, found in (('named', CJK_PERSON.match(clause)), ('named', EN_PERSON.match(clause)), ('bare', CJK_BARE.match(clause)),
                        ('bare', EN_BARE.match(clause)), ('named', EN_NAME.match(clause)),
                        ('pronoun', CJK_PRONOUN.match(clause)), ('pronoun', EN_PRONOUN.match(clause))):
        if found:
            groups = found.groupdict()
            det, who = (groups.get('det') or '').lower(), re.sub(r'\s+', ' ', groups.get('who') or found.group())
            whose = det in ('his', 'her', 'their', 'my', 'our')     # his father is not her father
            key = (det + ' ' + who if whose else who).lower().replace('的', '')
            called = who if not det else (det.capitalize() if whose else 'The other' if det in ('another', 'the other') else 'The') + ' ' + who.lower()
            return dict(kind=kind, who=key, told=groups.get('who'), called=called, other=bool(groups.get('other')) or det in ('another', 'the other'),
                        fresh=bool(groups.get('one')) or det in ('a', 'an', 'one'))
    return None


def alike(known, found):
    """The one told of before: an old man, then the man. The other way round, a man and then an old man, is not plain."""
    return known == found or known.endswith(' ' + found) or not known.isascii() and len(found) > 1 and known.endswith(found)


def introduced(scene, start, match, line, following):
    """(subject, again, own) of the words that bring in one quote. `start` is the end of the quote before it; again: they go on with whoever
    spoke last (又补了一句); own: there are such words before it, so that it does not go on with the quote before."""
    lead = STOP.split(scene[start:match.start()].rstrip(' \t\u3000'))[-1]
    if not plain(lead):
        # Nothing before it in its sentence: “好的。”老人点头说。 or "Hi," Mia said. Words that end in a colon, or in a comma after a finished
        # line, bring in the next quote.
        after = scene[match.end():following]
        found = SAID_AFTER.match(after)
        if not found or not STOP.search(after) and re.search(r'[:：]\s*$' if line[-1] in ',，' else r'[:：,，]\s*$', after):
            return None, False, False
        return subject(found.group('last') or found.group('first')), False, False
    again, unknown = False, False
    for clause in reversed([clause.strip() for clause in re.split('[，、,;；]', lead) if plain(clause)]):
        found = subject(clause)
        rest = EN_JOIN.sub('', re.sub(r'^(?:[他她它](?:们|俩)?|(?:he|she|they)\s)', '', clause, count=1, flags=re.I), count=1).strip()
        more = bool(CJK_AGAIN.match(rest) or EN_AGAIN.match(rest))
        again = again or more
        if found:
            return found, again, True
        unknown = unknown or not more and not CJK_PAUSE.match(clause)
    return None, again and not unknown, True


def people(scene):
    """({line: person}, {person: their words}) of a scene: persons are numbers from 0 in the order they speak, None for a line whose
    speaker is not plain. The words are kept only where they are English, for the description that is written in it."""
    quotes, known, lines, words = spoken_quotes(scene), [], {}, {}
    last, start, led = None, 0, False
    for at, (match, line) in enumerate(quotes):
        found, again, own = introduced(scene, start, match, line, quotes[at + 1][0].start() if at + 1 < len(quotes) else len(scene))
        if not own and not found and at and continued(scene, match):
            # "Run," Mia said. "Now." goes on. Where the quote before had its own words, these name who says this one: The mother sighs. "Please."
            between = [part for part in STOP.split(scene[start:match.start()]) if plain(part)]
            found, again = (subject(between[-1]), False) if led and between else (None, True)
        person = None
        same = [n for n, one in enumerate(known) if found and one['kind'] == found['kind'] and alike(one['who'], found['who'])]
        if found is None:
            person = last if again else None
        elif not same and not found['other'] and any(alike(found['who'], one['who']) for one in known):
            person = None
        elif found['kind'] == 'pronoun':
            named = any(one['kind'] != 'pronoun' for one in known)
            if same:
                person = same[0] if not named or last == same[0] else None
            elif not named:
                person = len(known)
            elif again and len(known) == 1:
                person = last       # 老师说…他又说. After two people he may be either of them.
        elif found['other'] and known:
            person = len(known) if len(known) == 1 or not same and found['kind'] == 'named' else None
        elif same and not found['fresh']:
            person = same[0] if len(same) == 1 else None
        elif not same and (found['kind'] != 'bare' or not known):
            person = len(known)
        if person is not None and person == len(known):
            known.append(found)
            if found['told'] and found['who'].isascii():
                words[person] = found['called']
        key = plain(line)
        lines[key] = person if lines.get(key, person) == person else None
        last, start, led = person, match.end(), own
    return lines, words

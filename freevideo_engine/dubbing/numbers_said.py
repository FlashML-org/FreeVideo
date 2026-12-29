"""English and Chinese decimals written as words before the speech model reads them: it misreads digits with a point ("3.5 miles"), and
reads words right. Whole numbers, years, 7:30 and 1,250 are read right as digits and stay.
"""
import re
import unicodedata

# Of the languages in Latin letters only English is rewritten: in German, French, Spanish... "3.500" means 3500.
# The words of a language are counted, as English has names such as Los Angeles and La Paz.
ENGLISH = set('the is are it its this that these those and of to for with from by at about them they their my you your we our she than only have '
              'has had be been were does did not just more less over under into out up add get got what when how who there here every each '
              'takes costs weighs miles feet inches hours minutes seconds days weeks years pounds degrees times cups spoons'.split())
FOREIGN = set('der die das und ist nicht ein eine kostet le la les des est pour dans de du el los las una por con che il del di sono het een'.split())
CJK_SIGNS = re.compile(r'[\u3000-\u303f\uff01-\uff60]')

ONES = ('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen '
        'nineteen').split()
TENS = 'twenty thirty forty fifty sixty seventy eighty ninety'.split()
MONEY = {'$': ('dollar', 'dollars', 'cent', 'cents'), '£': ('pound', 'pounds', 'penny', 'pence'), '€': ('euro', 'euros', 'cent', 'cents')}

# A decimal has one point: versions, addresses and dates have more. Its sign, money sign and percent sign are read with it.
DECIMAL = re.compile(r'(?P<minus>(?<![^\s(\[{])[-−])?(?:(?P<money>[$€£])(?P<owed>[-−])?)?'
                     r'(?<![\d.])(?<!\d,)(?P<whole>\d{1,3}(?:,\d{3})+|\d+)?\.(?P<part>\d+)(?!\d|\.\d)(?P<percent>\s?%)?')
# After money these stay with the number, before the name of the money.
SCALE = re.compile(r'\s?(million|billion|trillion|thousand|bn|k|m)(?![^\W\d_])', re.IGNORECASE)
SHORT = dict(k='thousand', m='million', bn='billion')
DASH = '-–'
NEAR = 200      # characters looked at on each side for the word a number stands in
# 7.30 without am or pm: after one of these words, with nothing measured behind it.
WHEN = re.compile(r'(?<![^\W\d_])(?:at|by|until|till|before|after|from|since|around)\s+(?:about\s+|around\s+)?\Z', re.IGNORECASE)
NO_UNIT = re.compile(r'''\s*(?:\Z|[^\w\s%°$€£'"-]|(?:on|in|to|and|or|for|the|this|that|every|each|when|if|with|sharp|today|tomorrow|tonight|yesterday|until|till|we|i|you|they|he|she|it)(?![^\W\d_]))''', re.IGNORECASE)
TIME = re.compile(r'\s*[ap]\.?m(?![^\W\d_])', re.IGNORECASE)
# A file name or an address: its digits are part of a name.
NAME = re.compile(r'://|www\.|\\|_|\S@\S|[^\W_]\.[^\W\d_]')
APM = re.compile(r'(?<![^\W\d_])[ap]\.m\.', re.IGNORECASE)

HAN = re.compile(r'[\u4e00-\u9fff]')
LATIN_WORD = re.compile(r'(?<![0-9A-Za-z\u00c0-\u024f])[A-Za-z\u00c0-\u024f]+')       # not the unit after a number
KANA_HANGUL = re.compile(r'[\u3040-\u30ff\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7ff]')
DIGITS = '零一二三四五六七八九'
YUAN = {'¥': '元', '￥': '元', '$': '美元', '€': '欧元', '£': '英镑'}
# A thousands comma has three digits behind it; any other comma separates numbers.
ZH_DECIMAL = re.compile(r'(?P<minus>[-−])?(?:(?P<money>[¥￥$€£])(?P<owed>[-−])?)?'
                        r'(?<![\d.])(?<!\d,(?=\d{3}(?!\d)))(?P<whole>\d{1,3}(?:,\d{3})+|\d+)\.(?P<part>\d+)(?!\d|\.\d)(?P<percent>\s?[%％])?')
ZH_SCALE = re.compile(r'万亿|千万|百万|万|亿|百')
ZH_NAMED = re.compile(r'\s?(?:[美欧日港]?元|块|英镑)')
ZH_DAY = re.compile(r'\s?[号號日]')
LATIN_NEXT = re.compile(r'\s?[A-Za-z]')
RUN = re.compile(r'[A-Za-z0-9._/:@\\-]+')       # what a file name or an address is written in
RANGE = '-–—~～到至'
BEFORE_RANGE = re.compile(r'(?<![\d.])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s?[%％])?\Z')
AFTER_RANGE = re.compile(r'[¥￥$€£]?\d+(?:,\d{3})*(?:\.\d+)?(?!\d|\.\d)')


def _latin(char):
    return char.isalpha() and 'LATIN' in unicodedata.name(char, '')


def _chinese(text):
    # An English sentence with a Chinese name in it is not read in Chinese.
    if len(HAN.findall(text)) <= len(LATIN_WORD.findall(text)) or KANA_HANGUL.search(text):
        return False
    return all(_latin(char) or char in 'µªºΩμ' or unicodedata.name(char, '').startswith(('CJK', 'IDEOGRAPHIC'))
               for char in set(text) if char.isalpha())


def _english(text):
    for char in text:
        if char.isalpha() and char not in 'µªºΩ':       # units and ordinals are no script of their own
            name = unicodedata.name(char, '')
            if 'LATIN' not in name and not name.startswith('MODIFIER LETTER'):
                return False
    if CJK_SIGNS.search(text):
        return False
    words = re.findall(r'[^\W\d_]+', text.lower())
    return sum(word in ENGLISH for word in words) > sum(word in FOREIGN for word in words)


def _number(digits):
    """A whole number as it is said: in words below 100, else as written, which is read right."""
    value = int(digits.replace(',', ''))
    if value >= 100:
        return digits
    if value < 20:
        return ONES[value]
    return TENS[value // 10 - 2] + ('-' + ONES[value % 10] if value % 10 else '')


def _point(whole, part):
    return ' '.join(([_number(whole)] if whole else []) + ['point'] + [ONES[int(digit)] for digit in part])


def _money(sign, whole, part, scale):
    one, many, small, smalls = MONEY[sign]
    if scale or len(part) != 2:
        return f'{_point(whole, part)}{" " + scale if scale else ""} {many}'
    whole, cents = whole or '0', int(part)
    said = []
    if int(whole.replace(',', '')) or not cents:
        said.append(f'{_number(whole)} {one if int(whole.replace(",", "")) == 1 else many}')
    if cents:
        said.append(f'{_number(part)} {small if cents == 1 else smalls}')
    return ' and '.join(said)


def _kept(text, found):
    """Whether what looks like a decimal is something else and stays as it is."""
    start, end = found.start(), found.end()
    if found['whole'] is None and start and not text[start - 1].isspace():
        return True
    before, after = re.search(r'\S*\Z', text[max(0, start - NEAR):start])[0], re.match(r'\S*', text[end:end + NEAR])[0]
    if NAME.search(APM.sub('', before + found[0] + after)):
        return True
    whole, part = found['whole'], found['part']
    if whole and len(whole) <= 3 and int(whole) and len(part) == 3:
        return True     # 3.500 is as often three thousand five hundred, copied from another language: left as written
    if found['money'] or found['percent'] or not whole or len(whole) > 2 or int(whole) > 23 or len(part) != 2 or int(part) > 59:
        return False
    return bool(TIME.match(text, end) or WHEN.search(text[max(0, start - NEAR):start]) and NO_UNIT.match(text, end))


def _numeral(value):
    """A whole number below 100,000,000 in Chinese characters."""
    high, low = divmod(value, 10000)
    if high:
        return _numeral(high) + '万' + (('零' if low < 1000 else '') + _numeral(low).replace('十', '一十', low < 20) if low else '')
    out, zero = '', False
    for size, unit in ((1000, '千'), (100, '百'), (10, '十'), (1, '')):
        digit = value // size % 10
        if digit:
            out += ('零' if zero else '') + DIGITS[digit] + unit
        zero = bool(out) and not digit
    return out[1:] if out.startswith('一十') else out or '零'


def _to(sign):
    return sign if sign in '到至' else '到'


def _said_chinese(text):
    names = [run.span() for run in RUN.finditer(text) if NAME.search(run[0])]
    out, at, name, owed = [], 0, 0, ''
    for found in ZH_DECIMAL.finditer(text):
        start, end, first = found.start(), found.end(), found.start('whole')
        whole = found['whole'].replace(',', '')
        while name < len(names) and names[name][1] <= first:
            name += 1
        if name < len(names) and names[name][0] <= first:
            continue
        if _latin(text[first - 1:first]) or text[first - 1:first] == '-' and _latin(text[first - 2:first - 1]):
            continue
        if len(whole) > 8 or len(whole) > 1 and int(whole[0]) == 0:
            continue
        # 12.28 before the word for a day is a date; $1.5 billion is English.
        if (found['money'] and LATIN_NEXT.match(text, end) or not found['money'] and not found['percent'] and ZH_DAY.match(text, end)
                and 1 <= int(whole) <= 12 and len(found['part']) <= 2 and 1 <= int(found['part']) <= 31):
            continue
        words = _numeral(int(whole)) + '点' + ''.join(DIGITS[int(digit)] for digit in found['part'])
        if found['percent']:
            words = '百分之' + words
        between = text[at:start]
        # The money of a range is said once, after its second number.
        money, owed = found['money'] or (owed if first <= at else ''), ''
        # The sign before the number: of a range, of a negative number, or neither.
        minus = found['minus'] if start >= at else None        # else it was read as the sign of a range
        sign, last = minus, start - 1
        if not sign and between and between[-1] in RANGE:
            sign, last = between[-1], start - 2
        previous = text[last:last + 1] if last >= 0 else ''
        number = BEFORE_RANGE.search(text[max(0, last + 1 - NEAR):last + 1]) if sign and sign in RANGE else None
        if number and not _latin(text[last - len(number[0]):last - len(number[0]) + 1]):
            between = between if minus else between[:-1]
            sold = len(between) - len(number[0]) - 1
            if not money and sold >= 0 and between[sold] in YUAN:
                money, between = between[sold], between[:sold] + between[sold + 1:]
            between += _to(sign)
        elif minus:
            signed = previous.isdigit() or _latin(previous) or previous and unicodedata.category(previous) == 'Pe'
            between += '' if signed else '负'
            words = (minus if signed else '') + words
        if found['owed']:
            words = '负' + words
        scale = ZH_SCALE.match(text, end) if money else None
        if scale:
            words, end = words + scale[0], scale.end()
        after = AFTER_RANGE.match(text, end + 1) if text[end:end + 1] and text[end] in RANGE else None
        if money and after and after[0][0] not in YUAN:
            if '.' in after[0]:
                owed = money
            else:
                words, end, after = words + _to(text[end]) + after[0], after.end(), None
                scale = ZH_SCALE.match(text, end)
                if scale:
                    words, end = words + scale[0], scale.end()
        if money and not owed and not ZH_NAMED.match(text, end):
            words += YUAN[money]
        at = end
        if after:
            words, at = words + _to(text[end]), end + 1
        out += [between, words]
    return ''.join(out) + text[at:]


def said(text):
    """`text` with its decimals written as words; unchanged unless it is Chinese or English."""
    if _chinese(text):
        return _said_chinese(text)
    if not _english(text):
        return text
    out, at = [], 0
    for found in DECIMAL.finditer(text):
        if _kept(text, found):
            continue
        start, end = found.start(), found.end()
        if found['money']:
            scale = SCALE.match(text, end)
            end = scale.end() if scale else end
            words = _money(found['money'], found['whole'], found['part'], SHORT.get(scale[1].lower(), scale[1]) if scale else '')
        else:
            words = _point(found['whole'], found['part'])
        words = ('minus ' if found['minus'] or found['owed'] else '') + words + (' percent' if found['percent'] else '')
        between = text[at:start]
        if start > 1 and between[-1:] in tuple(DASH) and text[start - 2].isdigit():      # a range, 3-4.5
            between = between[:-1] + ' to '
        elif start and text[start - 1].isalpha():
            words = ' ' + words
        at = end
        if text[end:end + 1].isalpha():
            words += ' '
        elif text[end:end + 1] and text[end] in DASH and re.match(r'[$€£]?\.?\d', text[end + 1:end + 4]):      # and 3.5-4
            words, at = words + ' to ', end + 1
        out += [between, words]
    return ''.join(out) + text[at:]

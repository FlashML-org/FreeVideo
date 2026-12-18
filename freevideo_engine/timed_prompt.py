"""Subtitle-style timed lines in a description, turned into MiniMax H3's timed prompt notation.

`0:02 Lin: You are late.` becomes `At 00:02.000, Lin (S1) begins saying: <d>[English] You are late.</d>`,
`0:07 cut: A corridor.` starts `[Shot 2] At 00:07.000, A corridor.` A description without timed lines, or one
already written in the H3 notation, is returned unchanged. web/timed_prompt.js is the same function; both
are checked against tests/fixtures/timed_prompt_cases.json.
"""
import re
from functools import lru_cache

from .i18n import keyword_list, keyword_words

# The same space set as ECMAScript's \s and trim(), written out so Python and JavaScript read a line alike.
SP = '\t\n\v\f\r \xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff'
SPACES = '\t\n\v\f\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff'
TIME = re.compile(r'^[ \t　]*([0-9]{1,3}):([0-5][0-9])(?:\.([0-9]{1,3}))?(?![0-9.:])[ \t　]*(.*)$')
LOOSE = re.compile(r'^[ \t　]*[0-9]{1,3}:[0-9]{1,2}(?![0-9:])')
SPEECH = re.compile(r'^@?([^:：' + SP + r'][^:：]{0,11}?)[ \t　]*[:：][ \t　]*([^' + SP + r'].*)$')
NAME_BREAK = re.compile(r'[,.;!?，。；！？]')
WRITTEN = re.compile(r'\[Shot [0-9]+\]|\bAt [0-9]{2,}:[0-9]{2}\.[0-9]{3}', re.ASCII)
CJK = re.compile('[぀-ヿ㐀-鿿]')
ENDS = '.!?。！？…"”'


# Cyrillic lines: Ukrainian or Russian, decided by weighing the words (tests/test_prompt_vlm_dialogue.py lists cases).
# Ukrainian words: those with і ї є ґ, and common words only Ukrainian writes (що, цей, вже, дуже ...). Russian words:
# those with ы э ъ ё, and common Russian words (и, что, это, как, он, нет ...). The line is Ukrainian only when it has
# more Ukrainian words; a tie is Russian. A name inside a sentence (a capitalised word after no sentence end, colon or
# semicolon: "Завтра я еду в Київ") and a Roman numeral (Пётр І, Екатерина ІІ) count for neither side; a line written
# in capitals is read in lower case first, so its words are not names. Belarusian ў, Kazakh ә ғ қ ң ө ұ ү һ and the
# Serbian and Macedonian ђ ѓ ѕ ј љ њ ћ ќ џ keep the Russian tag, the closest of the two.
# Known limits: Ukrainian with neither kind of word (Я тебе кохаю, Я чекаю на тебе) reads as Russian, and Belarusian or
# Kazakh with і but none of their own letters (Мен білемін) as Ukrainian.
UKRAINIAN_LETTERS = re.compile('[\u0404\u0406\u0407\u0454\u0456\u0457\u0490\u0491]')
RUSSIAN_LETTERS = re.compile('[\u042b\u044b\u042d\u044d\u042a\u044a\u0401\u0451]')
OTHER_CYRILLIC = re.compile('[\u040e\u045e\u0492\u0493\u049a\u049b\u04a2\u04a3\u04ae\u04af\u04b0\u04b1\u04ba\u04bb\u04d8\u04d9'
                            '\u04e8\u04e9\u0402\u0403\u0405\u0408-\u040c\u040f\u0452\u0453\u0455\u0458-\u045c\u045f]')
UKRAINIAN_WORDS = frozenset('що щоб цей цього ця цю ці вже дуже щось немає тобі зараз дякую'.split())
RUSSIAN_WORDS = frozenset('и что чтобы это этот эта как он она они его меня тебя где когда если нет есть но или только '
                          'еще мне с к'.split())
CYRILLIC_WORD = re.compile("[\u0400-\u04ff](?:['\u2019\u02bc]?[\u0400-\u04ff])*")
# What may stand between the end of a sentence (or a colon) and the next word.
OPENING = ' \t\n\r"\'\u00ab\u00bb\u201c\u201d\u201e\u2018\u2019()[]\u2014\u2013-'
ROMAN = frozenset('\u0406\u0425')


def ukrainian(words):
    if OTHER_CYRILLIC.search(words):
        return False
    if not re.search('[\u0430-\u045f\u0491]', words):
        words = words.lower()
    ukrainian_words = russian_words = 0
    for match in CYRILLIC_WORD.finditer(words):
        word = match.group(0)
        lower = word.lower()
        if RUSSIAN_LETTERS.search(word) or lower in RUSSIAN_WORDS:
            russian_words += 1
        elif lower in UKRAINIAN_WORDS:
            ukrainian_words += 1
        elif UKRAINIAN_LETTERS.search(word):
            before = words[:match.start()].rstrip(OPENING)
            inside = bool(before) and before[-1] not in '.!?:;\u2026'
            if set(word) <= ROMAN and before:
                continue
            if inside and word[0].isupper() and (len(word) == 1 or any(c.islower() for c in word[1:])):
                continue
            ukrainian_words += 1
    return ukrainian_words > russian_words


@lru_cache(maxsize=64)
def _cuts(own):
    """(line, bare) patterns for the built-in cut words ("Cut:", "切：") and a language's own (_meta.keywords.cut)."""
    source = '(?:' + '|'.join(re.escape(word) for word in keyword_words('cut', own)) + ')'
    return re.compile('^' + source + r'[ \t　]*[:：][ \t　]*(.*)$'), re.compile('^' + source + '$')


# Lines in Latin letters: English, or one of the languages the page is offered in (Spanish, Portuguese, French,
# German, Italian, Turkish, Indonesian, Vietnamese), by weighing the words. A common word of a language counts for it
# (a word two languages write counts for both: que, la, no); a word in no list counts for the languages whose letters
# it has (ñ Spanish, ã Portuguese, ß German, ı ğ ş Turkish, ơ ư đ Vietnamese ...), and ¿ ¡ for Spanish. English
# lists the words it writes too (die, gut, soy, gel), and sounds (Ha ha! Um... La la la) count for nothing alone. The
# most counted language is the line's; a tie with English is English when a word only English has is in the line, so a
# name or loanword (José, café) in an English line keeps it English. A line with no word of any language (Mia! OK.)
# or another tie (Te amo, Die, monster!) takes the language of the words around it (context, e.g. the scene) and
# otherwise the first of the tied in the order above (English first). Known limits: a short line with no common word
# (Estuve esperando) counts only its letters, and a language not listed (Dutch, Polish) reads as English or the
# nearest listed one.
LATIN = ('English', 'Spanish', 'Portuguese', 'French', 'German', 'Italian', 'Turkish', 'Indonesian', 'Vietnamese')
LATIN_WORDS = {
    'English': 'the and of with is are was were she he his her him they their them this that from into while for an '
               'as by its then there who which says said a in on at to it you we i be not no up down over under out '
               'off my your our me us do does did have has had will would can could hello hi hey yes yeah okay ok '
               'please thanks thank sorry wait look here come go stop good bye what where why how help let know '
               'love just right now see get got want need think tell where when never always again too very much '
               'die den bin gut tag soy con dice hay lo boa sim ma ton dove per gel git al mira',
    'Spanish': 'hola gracias adiós adios sí señor señora señorita qué cómo dónde cuándo por porque pero muy el la '
               'los las unos unas una yo tú usted ustedes ellos ellas nosotros vamos mira espera ven aquí ahora '
               'nada todo bueno buenos buenas días noches mañana amigo amiga es está estás estoy eres soy somos '
               'estamos tengo tienes tiene hay del al con para te lo y que no se mi tu quiero puedo vale claro '
               'perdón siento hasta luego también de un dice responde pregunta grita susurra',
    'Portuguese': 'olá ola obrigado obrigada sim não você vocês eu ele ela nós eles elas está estou é muito tudo '
                  'isso isto aqui agora vamos meu minha seu sua também já bom boa dia noite tchau por favor com do '
                  'da dos das que um uma o e em no na nos nas mas te se me de diz pergunta',
    'French': 'bonjour bonsoir salut merci oui non je tu il elle nous vous ils elles est suis es sont ça ce cette '
              'ces mais très bien moi toi lui leur mon ma mes ton ta tes sa ses au aux voilà allez allons viens '
              'attends regarde pourquoi comment quoi où qui que et avec dans pas rien tout le la les un une des du '
              'de ne qu revoir madame monsieur mademoiselle chérie chéri alors encore toujours peut être vite '
              'arrête me te se dit répond demande murmure crie',
    'German': 'ich du er sie wir ihr es ist bin bist sind nicht ja nein danke bitte hallo guten tag morgen abend '
              'nacht tschüss und oder aber mit der die das den dem ein eine einen kein keine was wie wo warum wer '
              'komm komme mal doch noch schon jetzt hier auf zu mein meine dein deine sein sehr gut los schnell '
              'warte hilfe liebe dich mich mir dir uns auch sagt ruft fragt flüstert antwortet',
    'Italian': 'ciao grazie prego sì buongiorno buonasera arrivederci io tu lui noi voi loro sono è non che il gli '
               'della dello degli delle perché come cosa dove quando questo questa quello quella bene molto anche '
               'ma mio tuo tua andiamo aspetta guarda vieni amore ecco basta allora ho hai ha abbiamo siamo sei un '
               'una uno di da per con la le lo mi ti ci si scusa piacere no e dice risponde chiede',
    'Turkish': 'merhaba evet hayır tamam lütfen teşekkürler teşekkür günaydın hoşça bir değil gel git bak dedi '
               'diyor sordu',
    'Indonesian': 'terima kasih selamat pagi malam siang tidak saya kamu aku kita kami mereka ini itu yang dengan '
                  'apa tolong maaf sudah belum ayo jangan iya sekarang mau bisa',
    'Vietnamese': 'xin chào không tôi bạn anh nói',
}
LATIN_WORDS = {name: frozenset(words.split()) for name, words in LATIN_WORDS.items()}
LATIN_LETTERS = {
    'ñ': 'Spanish', 'ã': 'Portuguese', 'õ': 'Portuguese', 'ß': 'German', 'ä': 'German', 'ö': 'German Turkish',
    'ü': 'German Turkish', 'ç': 'French Portuguese Turkish', 'œ': 'French', 'î': 'French', 'û': 'French',
    'ë': 'French', 'ï': 'French', 'ÿ': 'French', 'â': 'French Portuguese', 'ê': 'French Portuguese',
    'ô': 'French Portuguese', 'è': 'French Italian', 'à': 'French Italian Portuguese', 'ù': 'French Italian',
    'ì': 'Italian', 'ò': 'Italian', 'á': 'Spanish Portuguese', 'í': 'Spanish Portuguese', 'ó': 'Spanish Portuguese',
    'ú': 'Spanish Portuguese', 'é': 'French Spanish Portuguese Italian', 'ı': 'Turkish', 'ğ': 'Turkish',
    'ş': 'Turkish', 'ă': 'Vietnamese', 'đ': 'Vietnamese', 'ơ': 'Vietnamese', 'ư': 'Vietnamese'}
LETTER = '[a-z\u00df-\u00f6\u00f8-\u00ff\u0100-\u024f\u1e00-\u1eff]'
LATIN_WORD = re.compile('%s+(?:-%s+)*' % (LETTER, LETTER))
# Words that are also English sounds (Ha ha! Um... Er... La la la, Yo!) and one-letter words of other languages
# (O Romeo!) count only beside a word that is not one of them.
LATIN_WEAK = frozenset('ha ho la um er yo'.split())
ARABIC = re.compile('[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufefc]')
PERSIAN = re.compile('[\u067e\u0686\u0698\u06a9\u06af\u06cc]')


def latin_counts(words):
    """(counts per language, the languages a word counted for alone)."""
    found = []
    for token in LATIN_WORD.findall(words.lower()):
        parts = token.split('-')
        # A letter joined by a hyphen is no word: E-mail, T-shirt.
        for word in [part for part in parts if len(part) > 1] if len(parts) > 1 else parts:
            listed = [name for name in LATIN if word in LATIN_WORDS[name]]
            if not listed:
                sets = [set(LATIN_LETTERS[c].split()) for c in word if c in LATIN_LETTERS]
                sets += [{'Vietnamese'}] if re.search('[\u1ea0-\u1ef9]', word) else []
                both = (set.intersection(*sets) or set.union(*sets)) if sets else set()
                listed = [name for name in LATIN if name in both]
            found.append((word, listed))
    strong = [word for word, listed in found if listed and word not in LATIN_WEAK]
    if not any(len(word) > 1 or word in LATIN_WORDS['English'] for word in strong):
        found = []
    # A sound counts only for a language another word of the line has: Ha ha, very funny! stays English.
    backed = {name for word, listed in found if word not in LATIN_WEAK for name in listed}
    found = [(word, [name for name in listed if name in backed] if word in LATIN_WEAK else listed)
             for word, listed in found]
    counts, sole = dict.fromkeys(LATIN, 0), set()
    for word, listed in found:
        for name in listed:
            counts[name] += 1
        sole.update(listed if len(listed) == 1 else ())
    if re.search('[\u00bf\u00a1]', words):
        counts['Spanish'] += 1
    return counts, sole


def latin(words, context=''):
    counts, sole = latin_counts(words)
    top = max(counts.values())
    tied = [name for name in LATIN if counts[name] == top]
    if len(tied) == 1:
        return tied[0]
    if 'English' in tied and 'English' in sole:
        return 'English'
    if context:
        around = latin_counts(context)[0]
        best = max(around[name] for name in tied)
        if best and [around[name] for name in tied].count(best) == 1:
            return next(name for name in tied if around[name] == best)
    return tied[0]


def language(words, context=''):
    """The language a spoken line is tagged with: by its letters, and for Latin or Cyrillic letters by its words; a
    Latin line that does not decide takes the language of its context (the text around it)."""
    if re.search('[぀-ヿ]', words):
        return 'Japanese'
    if re.search('[가-힯]', words):
        return 'Korean'
    if re.search('[一-鿿]', words):
        return 'Chinese'
    if re.search('[Ѐ-ӿ]', words):
        return 'Ukrainian' if ukrainian(words) else 'Russian'
    if ARABIC.search(words):
        return 'Persian' if PERSIAN.search(words) else 'Arabic'
    return latin(words, context)


def clock(ms):
    return '%02d:%02d.%03d' % (ms // 60000, ms // 1000 % 60, ms % 1000)


def sentence(words):
    words = words.strip(SPACES)
    if not words or words[-1] in ENDS:
        return words
    return words + ('。' if CJK.search(words) else '.')


def parse(text, cut_words=()):
    """(head lines, timed lines, errors); a timed line is {n, ms, kind, who, words}. `cut_words`: the language's own
    words for a new shot, besides "Cut" and "切" (language_keywords(tag)['cut'] in freevideo_engine/i18n.py)."""
    head, lines, errors = [], [], []
    CUT, CUT_BARE = _cuts(tuple(keyword_list(cut_words)))
    for n, raw in enumerate(re.split(r'\r\n|\r|\n', text), 1):
        found = TIME.match(raw)
        if not found:
            if LOOSE.match(raw):
                errors.append({'line': n, 'code': 'bad_time'})
            elif raw.strip(SPACES):
                head.append(raw.strip(SPACES))
            continue
        minutes, seconds, fraction, rest = found.groups()
        ms = (int(minutes) * 60 + int(seconds)) * 1000 + int((fraction or '').ljust(3, '0'))
        rest = rest.strip(SPACES)
        row = {'n': n, 'ms': ms, 'kind': 'event', 'who': '', 'words': rest}
        cut, speech = CUT.match(rest), SPEECH.match(rest)
        if cut or CUT_BARE.match(rest):
            row.update(kind='cut', words=(cut.group(1) if cut else '').strip(SPACES))
        elif speech and not NAME_BREAK.search(speech.group(1)):
            row.update(kind='speech', who=speech.group(1).strip(SPACES), words=speech.group(2).strip(SPACES))
        if not row['words']:
            errors.append({'line': n, 'code': 'empty_cut' if row['kind'] == 'cut' else 'bad_time'})
            continue
        lines.append(row)
    return head, lines, errors


def convert(text, seconds, speakers=None, offset=0, cut_words=()):
    """{text, errors, timed}: errors name the lines left out ({line, code}); the caller stops on any.
    Times are read on a ruler that starts `offset` seconds before this text's first second. `cut_words` as in parse."""
    if not isinstance(text, str) or WRITTEN.search(text):
        return {'text': text, 'errors': [], 'timed': False}
    head, lines, errors = parse(text, cut_words)
    if not lines and not errors:
        return {'text': text, 'errors': [], 'timed': False}
    limit = round(seconds * 1000)
    kept = []
    shift = round(offset * 1000)
    for row in lines:
        row['ms'] -= shift
        if row['ms'] < 0 or row['ms'] >= limit:
            errors.append({'line': row['n'], 'code': 'out_of_range'})
        else:
            kept.append(row)
    errors.sort(key=lambda e: e['line'])
    ids = dict(speakers or {})
    shots = [{'ms': 0, 'open': ' '.join(head), 'parts': []}]
    for row in sorted(kept, key=lambda r: (r['ms'], r['kind'] != 'cut', r['kind'] == 'speech')):
        if row['kind'] == 'cut' and row['ms'] > 0:
            if shots[-1]['ms'] == row['ms']:
                shots[-1]['open'] = (shots[-1]['open'] + ' ' + sentence(row['words'])).strip(SPACES)
            else:
                shots.append({'ms': row['ms'], 'open': sentence(row['words']), 'parts': []})
            continue
        at = 'At %s, ' % clock(row['ms']) if row['ms'] > 0 else ''
        if row['kind'] == 'cut':
            shots[0]['open'] = (shots[0]['open'] + ' ' + sentence(row['words'])).strip(SPACES)
        elif row['kind'] == 'event':
            shots[-1]['parts'].append(at + sentence(row['words']))
        else:
            if row['who'] not in ids:
                ids[row['who']] = max(ids.values(), default=0) + 1
            shots[-1]['parts'].append('%s%s (S%d) begins saying: <d>[%s] %s</d>'
                                      % (at, row['who'], ids[row['who']], language(row['words'], text), row['words']))
    out = []
    for index, shot in enumerate(shots, 1):
        label = '[Shot 1]' if index == 1 else '[Shot %d] At %s,' % (index, clock(shot['ms']))
        out.append(' '.join(part for part in (label, shot['open'], *shot['parts']) if part))
    return {'text': ' '.join(out), 'errors': errors, 'timed': True}


def timed_text(text, seconds, cut_words=()):
    """The converted text, or the text as typed when a line could not be read (web/timed_prompt.js timedText)."""
    done = convert(text, seconds, cut_words=cut_words)
    return text if done['errors'] else done['text']

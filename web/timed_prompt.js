// Subtitle-style timed lines in a description, turned into MiniMax H3's timed prompt notation.
// Same function as freevideo_engine/timed_prompt.py; both are checked against tests/fixtures/timed_prompt_cases.json.
// A new shot is written "Cut: ..." or "切：..." in any language; a language file may name its own word for it
// (_meta.keywords.cut in web/locales/<tag>.json), which is read in that language's page as well.
import { KEYWORDS, keywordList, keywordSource } from './i18n.js';

// A line may say until when (0:02-0:05, 0:02 - 0:05:): it begins at the first.
const TIME = /^[ \t　]*(\d{1,3}):([0-5]\d)(?:\.(\d{1,3}))?(?:[ \t　]*[-\u2013\u2014~\uff5e\u301c\u5230\u81f3][ \t　]*\d{1,3}:[0-5]\d(?:\.\d{1,3})?(?!\d)[:：]?)?(?![\d.:])[ \t　]*([^\r\n]*)$/;
const LOOSE = /^[ \t　]*\d{1,3}:\d{1,2}(?![\d:])/;
// The shape of the picture at the start of a line ("9:16 vertical", "16:9, film grain"): no time, unless the times before it lead up to it.
const SHAPE = /^[ \t　]*(1:1|16:9|9:16|4:3|3:4|3:2|2:3|4:5|5:4|21:9|9:21|2:1|1:2|16:10)(?![\d.:]|[ \t　]*[-\u2013\u2014~\uff5e\u301c\u5230\u81f3][ \t　]*\d)/;
const LEADS_UP = 30;      // seconds
const SPEECH = /^@?([^:：\s　][^:：]{0,11}?)[ \t　]*[:：][ \t　]*(\S[^\r\n]*)$/;
const NAME_BREAK = /[,.;!?，。；！？]/;
const WRITTEN = /\[Shot \d+\]|\bAt \d{2,}:\d{2}\.\d{3}/;
const CJK = /[぀-ヿ㐀-鿿]/;
const ENDS = '.!?。！？…"”؟۔।';

// Cyrillic lines: Ukrainian or Russian, by weighing the words; the same rule as freevideo_engine/timed_prompt.py, which says why.
const UKRAINIAN_LETTERS = /[\u0404\u0406\u0407\u0454\u0456\u0457\u0490\u0491]/;
const RUSSIAN_LETTERS = /[\u042b\u044b\u042d\u044d\u042a\u044a\u0401\u0451]/;
const OTHER_CYRILLIC = /[\u040e\u045e\u0492\u0493\u049a\u049b\u04a2\u04a3\u04ae\u04af\u04b0\u04b1\u04ba\u04bb\u04d8\u04d9\u04e8\u04e9\u0402\u0403\u0405\u0408-\u040c\u040f\u0452\u0453\u0455\u0458-\u045c\u045f]/;
const UKRAINIAN_WORDS = new Set('що щоб цей цього ця цю ці вже дуже щось немає тобі зараз дякую'.split(' '));
const RUSSIAN_WORDS = new Set('и что чтобы это этот эта как он она они его меня тебя где когда если нет есть но или только еще мне с к'.split(' '));
const CYRILLIC_WORD = /[\u0400-\u04ff](?:['\u2019\u02bc]?[\u0400-\u04ff])*/g;
const OPENING = /[ \t\n\r"'\u00ab\u00bb\u201c\u201d\u201e\u2018\u2019()[\]\u2014\u2013-]+$/;
const ROMAN = /^[\u0406\u0425]+$/;
const isUpper = ch => ch !== ch.toLowerCase();
const isLower = ch => ch !== ch.toUpperCase();

function ukrainian(words) {
    if (OTHER_CYRILLIC.test(words)) return false;
    if (!/[\u0430-\u045f\u0491]/.test(words)) words = words.toLowerCase();
    let ukrainianWords = 0, russianWords = 0;
    for (const match of words.matchAll(CYRILLIC_WORD)) {
        const word = match[0], lower = word.toLowerCase();
        if (RUSSIAN_LETTERS.test(word) || RUSSIAN_WORDS.has(lower)) russianWords += 1;
        else if (UKRAINIAN_WORDS.has(lower)) ukrainianWords += 1;
        else if (UKRAINIAN_LETTERS.test(word)) {
            const before = words.slice(0, match.index).replace(OPENING, '');
            const inside = Boolean(before) && !'.!?:;\u2026'.includes(before[before.length - 1]);
            if (ROMAN.test(word) && before) continue;
            if (inside && isUpper(word[0]) && (word.length === 1 || [...word.slice(1)].some(isLower))) continue;
            ukrainianWords += 1;
        }
    }
    return ukrainianWords > russianWords;
}

// The cut word of a line ("Cut:", "切：", and the language's own, see _meta.keywords.cut), compiled once for a list of words.
const cutPatterns = new Map();
function cuts(words) {
    const own = keywordList(words), key = own.join('\u0001');
    if (!cutPatterns.has(key)) {
        const source = keywordSource('cut', own);
        cutPatterns.set(key, {line: new RegExp(`^${source}[ \\t　]*[:：][ \\t　]*([^\\r\\n]*)$`), bare: new RegExp(`^${source}$`)});
    }
    return cutPatterns.get(key);
}

// Latin-letter lines: English or a language the page is offered in, by weighing the words; the same rule as
// freevideo_engine/timed_prompt.py, which says why.
const LATIN = ['English', 'Spanish', 'Portuguese', 'French', 'German', 'Italian', 'Turkish', 'Indonesian', 'Vietnamese'];
const LATIN_WORDS = Object.fromEntries(Object.entries({
    English: 'the and of with is are was were she he his her him they their them this that from into while for an as by '
           + 'its then there who which says said a in on at to it you we i be not no up down over under out off my your '
           + 'our me us do does did have has had will would can could hello hi hey yes yeah okay ok please thanks thank '
           + 'sorry wait look here come go stop good bye what where why how help let know love just right now see get got '
           + 'want need think tell where when never always again too very much die den bin gut tag soy con dice hay lo '
           + 'boa sim ma ton dove per gel git al mira',
    Spanish: 'hola gracias adiós adios sí señor señora señorita qué cómo dónde cuándo por porque pero muy el la los las '
           + 'unos unas una yo tú usted ustedes ellos ellas nosotros vamos mira espera ven aquí ahora nada todo bueno '
           + 'buenos buenas días noches mañana amigo amiga es está estás estoy eres soy somos estamos tengo tienes tiene '
           + 'hay del al con para te lo y que no se mi tu quiero puedo vale claro perdón siento hasta luego también de un '
           + 'dice responde pregunta grita susurra',
    Portuguese: 'olá ola obrigado obrigada sim não você vocês eu ele ela nós eles elas está estou é muito tudo isso isto '
              + 'aqui agora vamos meu minha seu sua também já bom boa dia noite tchau por favor com do da dos das que um '
              + 'uma o e em no na nos nas mas te se me de diz pergunta',
    French: 'bonjour bonsoir salut merci oui non je tu il elle nous vous ils elles est suis es sont ça ce cette ces mais '
          + 'très bien moi toi lui leur mon ma mes ton ta tes sa ses au aux voilà allez allons viens attends regarde '
          + 'pourquoi comment quoi où qui que et avec dans pas rien tout le la les un une des du de ne qu revoir madame '
          + 'monsieur mademoiselle chérie chéri alors encore toujours peut être vite arrête me te se dit répond demande '
          + 'murmure crie',
    German: 'ich du er sie wir ihr es ist bin bist sind nicht ja nein danke bitte hallo guten tag morgen abend nacht '
          + 'tschüss und oder aber mit der die das den dem ein eine einen kein keine was wie wo warum wer komm komme mal '
          + 'doch noch schon jetzt hier auf zu mein meine dein deine sein sehr gut los schnell warte hilfe liebe dich '
          + 'mich mir dir uns auch sagt ruft fragt flüstert antwortet',
    Italian: 'ciao grazie prego sì buongiorno buonasera arrivederci io tu lui noi voi loro sono è non che il gli della '
           + 'dello degli delle perché come cosa dove quando questo questa quello quella bene molto anche ma mio tuo tua '
           + 'andiamo aspetta guarda vieni amore ecco basta allora ho hai ha abbiamo siamo sei un una uno di da per con '
           + 'la le lo mi ti ci si scusa piacere no e dice risponde chiede',
    Turkish: 'merhaba evet hayır tamam lütfen teşekkürler teşekkür günaydın hoşça bir değil gel git bak dedi diyor sordu',
    Indonesian: 'terima kasih selamat pagi malam siang tidak saya kamu aku kita kami mereka ini itu yang dengan apa '
              + 'tolong maaf sudah belum ayo jangan iya sekarang mau bisa',
    Vietnamese: 'xin chào không tôi bạn anh nói',
}).map(([name, words]) => [name, new Set(words.split(' '))]));
const LATIN_LETTERS = {
    'ñ': 'Spanish', 'ã': 'Portuguese', 'õ': 'Portuguese', 'ß': 'German', 'ä': 'German', 'ö': 'German Turkish',
    'ü': 'German Turkish', 'ç': 'French Portuguese Turkish', 'œ': 'French', 'î': 'French', 'û': 'French', 'ë': 'French',
    'ï': 'French', 'ÿ': 'French', 'â': 'French Portuguese', 'ê': 'French Portuguese', 'ô': 'French Portuguese',
    'è': 'French Italian', 'à': 'French Italian Portuguese', 'ù': 'French Italian', 'ì': 'Italian', 'ò': 'Italian',
    'á': 'Spanish Portuguese', 'í': 'Spanish Portuguese', 'ó': 'Spanish Portuguese', 'ú': 'Spanish Portuguese',
    'é': 'French Spanish Portuguese Italian', 'ı': 'Turkish', 'ğ': 'Turkish', 'ş': 'Turkish', 'ă': 'Vietnamese',
    'đ': 'Vietnamese', 'ơ': 'Vietnamese', 'ư': 'Vietnamese'
};
const LETTER = '[a-z\u00df-\u00f6\u00f8-\u00ff\u0100-\u024f\u1e00-\u1eff]';
const LATIN_WORD = new RegExp(`${LETTER}+(?:-${LETTER}+)*`, 'g');
const LATIN_WEAK = new Set('ha ho la um er yo'.split(' '));
const ARABIC = /[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufefc]/;
const PERSIAN = /[\u067e\u0686\u0698\u06a9\u06af\u06cc]/;
// Urdu, and the letters that show a language by themselves: the same rules as freevideo_engine/timed_prompt.py, which says why.
const URDU = /[\u0679\u0688\u0691\u06ba\u06c1-\u06c3\u06d2\u06d3]/;
const NOT_URDU = /[\u067a-\u067d\u067f\u0680\u0681\u0683-\u0685\u0687\u0689-\u068f\u0693\u0695\u0696\u0699\u069a\u06a6\u06aa\u06ad\u06b1\u06b3\u06b5\u06bb\u06c6-\u06c8\u06cb\u06cd\u06ce\u06d0\u06d5]/;
const OTHER_THAN_URDU = /[\u064a\u0643\u0629\u0649\u0625\u0647\u200c]|(?<![\u0621-\u064a\u0671-\u06d3])(?:است|را|می|من|این|کجا|کجاست|چیست)(?![\u0621-\u064a\u0671-\u06d3])/;
const URDU_NAMED = /(?<![A-Za-z])Urdu(?![A-Za-z])|乌尔都|烏爾都/;
const SCRIPTS = [
    ['Hindi', /[\u0904-\u0939]/],
    ['Bengali', /[\u0985-\u09b9]/],
    ['Punjabi', /[\u0a05-\u0a39]/],
    ['Gujarati', /[\u0a85-\u0ab9]/],
    ['Tamil', /[\u0b85-\u0bb9]/],
    ['Telugu', /[\u0c05-\u0c39]/],
    ['Kannada', /[\u0c85-\u0cb9]/],
    ['Malayalam', /[\u0d05-\u0d39]/],
    ['Sinhala', /[\u0d85-\u0dc6]/],
    ['Thai', /[\u0e01-\u0e2e]/],
    ['Lao', /[\u0e81-\u0eae]/],
    ['Burmese', /[\u1000-\u1021]/],
    ['Khmer', /[\u1780-\u17a2]/],
    ['Hebrew', /[\u05d0-\u05ea]/],
    ['Georgian', /[\u10d0-\u10f0]/],
    ['Armenian', /[\u0531-\u0587]/],
    ['Amharic', /[\u1200-\u135a]/],
    ['Greek', /[\u0370-\u03ff\u1f00-\u1fff]{2}/],
];

function script(words) {
    for (const [name, letters] of SCRIPTS) {
        if (!letters.test(words)) continue;
        const parts = words.split(/\s+/), own = parts.filter(part => letters.test(part));
        const others = parts.filter(part => !letters.test(part) && /[A-Za-z\u00c0-\u024f]/.test(part));
        const long = list => list.reduce((sum, part) => sum + [...part].length, 0);
        if (own.length >= others.length || long(own) >= long(others)) return name;
    }
    return null;
}

function urdu(words) {
    return !NOT_URDU.test(words) && (URDU.test(words) || words.includes('\u06be') && PERSIAN.test(words));
}

// [counts per language, the languages a word counted for alone].
function latinCounts(words) {
    let found = [];
    for (const [token] of words.toLowerCase().matchAll(LATIN_WORD)) {
        const parts = token.split('-');
        // A letter joined by a hyphen is no word: E-mail, T-shirt.
        for (const word of parts.length > 1 ? parts.filter(part => part.length > 1) : parts) {
            let listed = LATIN.filter(name => LATIN_WORDS[name].has(word));
            if (!listed.length) {
                const sets = [...word].filter(c => c in LATIN_LETTERS).map(c => LATIN_LETTERS[c].split(' '));
                if (/[\u1ea0-\u1ef9]/.test(word)) sets.push(['Vietnamese']);
                const both = LATIN.filter(name => sets.length && sets.every(set => set.includes(name)));
                listed = both.length ? both : LATIN.filter(name => sets.some(set => set.includes(name)));
            }
            found.push([word, listed]);
        }
    }
    const strong = found.filter(([word, listed]) => listed.length && !LATIN_WEAK.has(word)).map(([word]) => word);
    if (!strong.some(word => [...word].length > 1 || LATIN_WORDS.English.has(word))) found = [];
    // A sound counts only for a language another word of the line has: Ha ha, very funny! stays English.
    const backed = new Set(found.filter(([word]) => !LATIN_WEAK.has(word)).flatMap(([, listed]) => listed));
    found = found.map(([word, listed]) =>
        [word, LATIN_WEAK.has(word) ? listed.filter(name => backed.has(name)) : listed]);
    const counts = Object.fromEntries(LATIN.map(name => [name, 0])), sole = new Set();
    for (const [word, listed] of found) {
        for (const name of listed) counts[name] += 1;
        if (listed.length === 1) sole.add(listed[0]);
    }
    if (/[\u00bf\u00a1]/.test(words)) counts.Spanish += 1;
    return [counts, sole];
}

function latin(words, context = '') {
    const [counts, sole] = latinCounts(words), top = Math.max(...Object.values(counts));
    const tied = LATIN.filter(name => counts[name] === top);
    if (tied.length === 1) return tied[0];
    if (tied.includes('English') && sole.has('English')) return 'English';
    if (context) {
        const around = latinCounts(context)[0], best = Math.max(...tied.map(name => around[name]));
        if (best && tied.filter(name => around[name] === best).length === 1) return tied.find(name => around[name] === best);
    }
    return tied[0];
}

// The language a spoken line is tagged with; a Latin line that does not decide takes the language of its context,
// and so does an Urdu one.
export function language(words, context = '') {
    if (/[぀-ヿ]/.test(words)) return 'Japanese';
    if (/[가-힯]/.test(words)) return 'Korean';
    if (/[一-鿿]/.test(words)) return 'Chinese';
    if (/[Ѐ-ӿ]/.test(words)) return ukrainian(words) ? 'Ukrainian' : 'Russian';
    if (ARABIC.test(words)) {
        if (urdu(words) || !OTHER_THAN_URDU.test(words) && !NOT_URDU.test(words)
            && (urdu(context) || URDU_NAMED.test(context))) return 'Urdu';
        return PERSIAN.test(words) ? 'Persian' : 'Arabic';
    }
    return script(words) || latin(words, context);
}

const pad = (value, width) => String(value).padStart(width, '0');
export const clock = ms => `${pad(Math.floor(ms / 60000), 2)}:${pad(Math.floor(ms / 1000) % 60, 2)}.${pad(ms % 1000, 3)}`;

function sentence(words) {
    words = words.trim();
    if (!words || ENDS.includes(words[words.length - 1])) return words;
    return words + (CJK.test(words) ? '。' : '.');
}

// The places in `rows` (the lines of a text) of those that begin with the shape of the picture.
function shapeLines(rows) {
    const found = new Set();
    let before = null;
    rows.forEach((row, index) => {
        const shape = SHAPE.exec(row), time = TIME.exec(row);
        const [minutes, seconds] = (shape ? shape[1].split(':') : time ? time.slice(1, 3) : [0, 0]).map(Number), at = minutes * 60 + seconds;
        if (shape && (before === null || at <= before || at - before > LEADS_UP)) found.add(index);
        else if (time) before = at;
    });
    return found;
}

export function parse(text, cutWords = KEYWORDS.cut) {
    const head = [], lines = [], errors = [], {line: CUT, bare: CUT_BARE} = cuts(cutWords);
    const rows = text.split(/\r\n|\r|\n/), shapes = shapeLines(rows);
    rows.forEach((raw, index) => {
        const n = index + 1, shape = shapes.has(index), found = shape ? null : TIME.exec(raw);
        if (!found) {
            if (!shape && LOOSE.test(raw)) errors.push({line: n, code: 'bad_time'});
            else if (raw.trim()) head.push(raw.trim());
            return;
        }
        const [, minutes, seconds, fraction, rest0] = found, rest = rest0.trim();
        const ms = (Number(minutes) * 60 + Number(seconds)) * 1000 + Number((fraction || '').padEnd(3, '0') || 0);
        const row = {n, ms, kind: 'event', who: '', words: rest};
        const cut = CUT.exec(rest), speech = SPEECH.exec(rest);
        if (cut || CUT_BARE.test(rest)) Object.assign(row, {kind: 'cut', words: (cut ? cut[1] : '').trim()});
        else if (speech && !NAME_BREAK.test(speech[1])) Object.assign(row, {kind: 'speech', who: speech[1].trim(), words: speech[2].trim()});
        if (!row.words) { errors.push({line: n, code: row.kind === 'cut' ? 'empty_cut' : 'bad_time'}); return; }
        lines.push(row);
    });
    return [head, lines, errors];
}

export function convert(text, seconds, speakers = null, offset = 0, cutWords = KEYWORDS.cut) {
    if (typeof text !== 'string' || WRITTEN.test(text)) return {text, errors: [], timed: false};
    const [head, lines, errors] = parse(text, cutWords);
    if (!lines.length && !errors.length) return {text, errors: [], timed: false};
    const limit = Math.round(seconds * 1000), kept = [];
    const shift = Math.round(offset * 1000);
    for (const row of lines) {
        row.ms -= shift;
        if (row.ms < 0 || row.ms >= limit) errors.push({line: row.n, code: 'out_of_range'});
        else kept.push(row);
    }
    errors.sort((a, b) => a.line - b.line);
    const ids = Object.assign(Object.create(null), speakers);
    const shots = [{ms: 0, open: head.join(' '), parts: []}];
    const rank = row => [row.kind !== 'cut', row.kind === 'speech'];
    const order = kept.map((row, i) => [row, i]).sort(([a, i], [b, j]) => a.ms - b.ms
        || rank(a)[0] - rank(b)[0] || rank(a)[1] - rank(b)[1] || i - j);
    for (const [row] of order) {
        const last = shots[shots.length - 1];
        if (row.kind === 'cut' && row.ms > 0) {
            if (last.ms === row.ms) last.open = `${last.open} ${sentence(row.words)}`.trim();
            else shots.push({ms: row.ms, open: sentence(row.words), parts: []});
            continue;
        }
        const at = row.ms > 0 ? `At ${clock(row.ms)}, ` : '';
        if (row.kind === 'cut') shots[0].open = `${shots[0].open} ${sentence(row.words)}`.trim();
        else if (row.kind === 'event') last.parts.push(at + sentence(row.words));
        else {
            if (!(row.who in ids)) ids[row.who] = Math.max(0, ...Object.values(ids)) + 1;
            last.parts.push(`${at}${row.who} (S${ids[row.who]}) begins saying: <d>[${language(row.words, text)}] ${row.words}</d>`);
        }
    }
    const out = shots.map((shot, index) => {
        const label = index === 0 ? '[Shot 1]' : `[Shot ${index + 1}] At ${clock(shot.ms)},`;
        return [label, shot.open, ...shot.parts].filter(Boolean).join(' ');
    });
    return {text: out.join(' '), errors, timed: true};
}

const shortClock = seconds => `${Math.floor(seconds / 60)}:${pad(Math.floor(seconds % 60), 2)}`;

// The first line the user has to fix, in one sentence; '' when every timed line can be used.
export function problem(text, seconds, t, offset = null, cutWords = KEYWORDS.cut) {
    const {errors} = convert(text, seconds, null, offset ?? 0, cutWords);
    if (!errors.length) return '';
    const {line, code} = errors[0], raw = text.split(/\r\n|\r|\n/)[line - 1] || '';
    const time = (/^[ \t　]*(\d{1,3}:\d{1,3}(?:\.\d{1,3})?)/.exec(raw) || [, ''])[1];
    const length = shortClock(seconds);
    if (code === 'out_of_range' && offset !== null) {
        const range = `${shortClock(offset)}\u2060–\u2060${shortClock(offset + seconds)}`;
        return t('Line {line} is at {time}, outside this part ({range}). Change it to a time within this part.',
            '第 {line} 行的时间 {time} 超出这一段（{range}），请改为这段内的时间。', { line, time, range });
    }
    if (code === 'out_of_range') return t('Line {line} is at {time}, beyond the video length ({length}). Change it to a time within {length}.',
        '第 {line} 行的时间 {time} 超出视频时长（{length}），请改为 {length} 以内的时间。', { line, time, length });
    if (code === 'empty_cut') return t('Line {line} has nothing after the cut. Describe the new shot.', '第 {line} 行的“切：”后面没有内容，请写出新镜头的画面。', { line });
    return t('The time "{time}" on line {line} is not valid. Write it as minutes:seconds, for example 0:05.',
        '第 {line} 行的时间“{time}”无法识别，请按“分:秒”书写，例如 0:05。', { time, line });
}

// What the model and the generator read: the converted text, or the typed text while a line is unusable.
export function timedText(text, seconds, offset = 0, cutWords = KEYWORDS.cut) {
    const done = convert(text, seconds, null, offset, cutWords);
    return done.errors.length ? text : done.text;
}

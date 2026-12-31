// Records are saved on the generation node: {name, words, added}. A phrase
// already written by the user has added=false, so it is never removed or
// reinserted after a manual edit. A missing table entry means lookup is pending.
// Where the phrase stands on its own: a word that only sits inside a longer one
// (sks in asks, TOK in Tokyo) is not the trigger. Only letters and digits of the
// phrase's own edges are checked, so a phrase in Chinese still matches in running text.
function phraseIndex(text, phrase, ignoreCase = false) {
    if (ignoreCase) { text = text.toLowerCase(); phrase = phrase.toLowerCase(); }
    const word = /[A-Za-z0-9_]/;
    const startsWord = word.test(phrase[0] ?? ''), endsWord = word.test(phrase.at(-1) ?? '');
    for (let index = text.indexOf(phrase); phrase && index >= 0; index = text.indexOf(phrase, index + 1)) {
        const end = index + phrase.length;
        if (!(startsWord && index > 0 && word.test(text[index - 1]))
            && !(endsWord && end < text.length && word.test(text[end]))) return index;
    }
    return -1;
}

function removeInsertion(prompt, words) {
    const index = phraseIndex(prompt, words);
    if (index < 0) return prompt;
    const before = prompt.slice(0, index), after = prompt.slice(index + words.length);
    const following = after.match(/^\s*,\s*/);
    if (following) return before + after.slice(following[0].length);
    const preceding = before.match(/,\s*$/);
    return (preceding ? before.slice(0, -preceding[0].length) : before) + after;
}

export function reconcileLoraTriggers(prompt, records, rows, wordsByName) {
    prompt = String(prompt ?? '');
    const names = [...new Set(rows.filter(row => row.enabled !== false && row.name).map(row => row.name))];
    const active = new Set(names);
    const previous = new Map((Array.isArray(records) ? records : [])
        .filter(row => row && typeof row.name === 'string' && typeof row.words === 'string' && row.words)
        .map(row => [row.name, {...row}]));
    const words = name => Object.hasOwn(wordsByName, name) ? String(wordsByName[name] ?? '').trim() : undefined;
    const retained = new Map([...previous].filter(([name, row]) => active.has(name)
        && (words(name) === undefined || words(name) === row.words)));
    const needed = new Set(names.map(name => words(name) ?? retained.get(name)?.words).filter(Boolean));
    const removed = new Set();
    for (const old of previous.values()) {
        if (old.added && !retained.has(old.name) && !needed.has(old.words) && !removed.has(old.words)) {
            prompt = removeInsertion(prompt, old.words); removed.add(old.words);
        }
    }
    // Shared phrases have joint ownership, including when one model replaces
    // another with the same phrase. Remove them only after the last owner leaves.
    const owned = new Set([...previous.values()].filter(row => row.added && phraseIndex(prompt, row.words) >= 0).map(row => row.words));
    const next = [], prefix = [];
    for (const name of names) {
        if (retained.has(name)) { next.push(retained.get(name)); continue; }
        const phrase = words(name);
        if (!phrase) continue;
        const present = phraseIndex([...prefix, prompt].join(', '), phrase, true) >= 0;
        const added = !present || owned.has(phrase);
        if (!present) { prefix.push(phrase); owned.add(phrase); }
        next.push({name, words: phrase, added});
    }
    return {prompt: [...prefix, ...(prompt ? [prompt] : [])].join(', '), records: next};
}

// One prompt per line: each non-empty line becomes its own prompt. A LoRA's trigger
// phrase is written once in the box (usually at the start of the first line), but every
// line is generated with that LoRA, so a line without the phrase gets it in front.
export function promptLines(text, phrases = []) {
    const words = [...new Set(phrases.map(phrase => String(phrase ?? '').trim()).filter(Boolean))];
    return String(text ?? '').split(/\r?\n/).map(line => line.trim()).filter(Boolean).map(line => {
        const missing = words.filter(phrase => phraseIndex(line, phrase, true) < 0);
        return [...missing, line].join(', ');
    });
}

// A line's own length, written at its end in square brackets: [8s], [8 s], [8秒], 【8秒】, [6.5s]. Only a marker at the
// line's end counts, so "the 90s" or "1990s" in the text is left alone. Returns the line without the marker, and the
// seconds (null when the line has none).
const LINE_SECONDS = /\s*[\[【]\s*(\d+(?:\.\d+)?)\s*(?:s|sec|秒)\s*[\]】]\s*$/i;
export function lineSeconds(line) {
    const text = String(line ?? '');
    const found = LINE_SECONDS.exec(text);
    return found ? {text: text.slice(0, found.index).trim(), seconds: Number(found[1])} : {text: text.trim(), seconds: null};
}

// The lengths of a whole prompt's lines. A bracketed one ([8s]) always counts; a bare one (8s) only where two or more
// lines all have a length, since otherwise it is likelier to be part of what the line describes.
const UNIT = '(?:seconds|second|secs|sec|сек|秒钟|秒|s|с)';
const NUMBER = '\\d+(?:\\.\\d+)?';
const BRACKETED = new RegExp(`(?:\\[\\s*(${NUMBER})\\s*${UNIT}\\s*\\]|【\\s*(${NUMBER})\\s*${UNIT}\\s*】|\\(\\s*(${NUMBER})\\s*${UNIT}\\s*\\)|（\\s*(${NUMBER})\\s*${UNIT}\\s*）)(?=[\\s.。]*$)`, 'i');
const BARE = new RegExp(`(${NUMBER})\\s*${UNIT}(?=[\\s.。]*$)`, 'i');
const SPAN = new RegExp(`\\d\\s*(?:${UNIT})?\\s*(?:[-–—~～]|到|至|(?<![a-z])to(?![a-z]))\\s*$`, 'i');
const DECADE = /(?<![a-z])(?:the|in|early|late|mid)[\s-]*$/i;
const TAIL = 40;
const DROPPED = /[\s,，、;；:：|/—–-]/;
const KEPT = /[.。!！?？]/;

// Where the length at a line's end stands, as indexes into the line; null when there is none.
function lengthAtEnd(line) {
    const cut = Math.max(0, line.length - TAIL), tail = line.slice(cut);
    let found = BRACKETED.exec(tail);
    if (found) return {bare: false, value: Number(found.slice(1).find(Boolean)), start: cut + found.index, end: cut + found.index + found[0].length};
    found = BARE.exec(tail);
    if (!found) return null;
    const before = tail.slice(0, found.index);
    // The cut of a longer line is not a line start.
    if (before ? !/(?:[\s,，、;；.。:：!！?？|/—–-]|时长|共)$/.test(before) : cut > 0) return null;
    if (/\d[.,:/]$/.test(before) || SPAN.test(before)) return null;       // 1/60s, 0:05s: the end of another number
    // The 1980s are no length, wherever they stand; the 80s only after a word that says so.
    if (/^(?:1\d|20)\d0s$/i.test(found[0]) || /^\d0s$/i.test(found[0]) && DECADE.test(before)) return null;
    return {bare: true, value: Number(found[1]), start: cut + found.index, end: cut + found.index + found[0].length};
}

// The line without its bare length. After a word or only a space the length is part of the sentence, so the line stays whole.
function withoutBare(line, start) {
    let end = line.slice(0, start).trimEnd().length;
    if (line.slice(0, end).endsWith('时长')) end -= 2;
    else if (line.slice(0, end).endsWith('共')) end -= 1;
    const before = line.slice(0, end).trimEnd();
    let kept = before.length;
    while (kept > 0 && DROPPED.test(before[kept - 1])) kept--;
    // Nothing but the length: no line at all.
    if (!kept) return '';
    return DROPPED.test(before.at(-1)) || KEPT.test(before.at(-1)) ? before.slice(0, kept) : line;
}

export function lineLengths(prompt, range = {shortest: 2, longest: null}) {
    const read = String(prompt ?? '').split(/\r?\n/).map(line => line.trim()).filter(Boolean)
        .map(line => ({line, length: lengthAtEnd(line)}));
    const all = read.every(row => row.length);
    const bareCounts = read.length >= 2 && all;
    const lines = [];
    read.forEach(({line, length}, index) => {
        let text = line, seconds = null, mark = null;
        if (length) {
            const without = length.bare ? withoutBare(line, length.start) : line.slice(0, length.start).trim();
            if (!without) return;
            if (!length.bare || bareCounts) {
                text = without; seconds = length.value; mark = {start: length.start, end: length.end};
            }
        }
        // `mark`: where the counted length is written in the trimmed line.
        lines.push({text, seconds, line: index + 1, mark});
    });
    const every = lines.length >= 2 && lines.every(({seconds}) => seconds !== null
        && seconds >= range.shortest && (range.longest == null || seconds <= range.longest));
    const missing = !all && read.some(row => row.length?.bare) ? read.findIndex(row => !row.length) + 1 : null;
    return {lines, every, missing};
}

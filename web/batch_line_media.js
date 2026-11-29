// One prompt per line: the media each line's video takes. A line that names media with @ (a <Picture N>, <Video N> or
// <Audio N> label, or "@name" of a character in the media list) takes only that media, in the order the line names it;
// a line that names none takes all the media that is on. First, last and timed frames are not named in a prompt: every
// line keeps them. The labels of a line are numbered again for the media it takes, the way the engine numbers them
// (by kind, in list order), so "<Picture 3>" of a line that takes only that picture goes as "<Picture 1>".
import {referenceKind} from './prompt_references.js';
import {castInRows, mentionRanges} from './cast_mention.js';

const TITLES = {image: 'Picture', video: 'Video', audio: 'Audio'};
const LABEL = /<(Picture|Video|Audio) (\d+)>/g;
// What the prompt box writes in place of a label whose media was taken out of the list (remapReferences), in every
// language of web/locales: a prompt keeps the one written before the page's language was changed. A test holds this
// list to the catalogs.
export const REMOVED = ['[Removed reference]', '[素材已移除]', '[Referencia eliminada]', '[Referência removida]', '[Référence supprimée]',
    '[Referenz entfernt]', '[Опорный материал удален]', '[Опорний файл вилучено]', '[Kaldırılan referans]', '[Referensi dihapus]'];

const isOn = row => row && row.enabled !== false;
const isReference = row => isOn(row) && row.role === 'reference' && typeof row.file === 'string' && referenceKind(row.file);

// The label of each reference row in this list: {"<Picture 1>": index, ...}, numbered by kind in list order (`off`:
// counting the rows that are turned off too, as the labels were before they were turned off).
export function labelsOf(rows, {off = false} = {}) {
    const counts = {image: 0, video: 0, audio: 0}, labels = new Map();
    rows.forEach((row, index) => {
        if (!(off ? isReference({...row, enabled: true}) : isReference(row))) return;
        const kind = referenceKind(row.file);
        labels.set(`<${TITLES[kind]} ${++counts[kind]}>`, index);
    });
    return labels;
}

// Where "@" and the word after it stand in a sentence, to keep them on one line: a word in any script but Han, with its
// combining marks ("@ não", "@ wählt", "@ görsel", "@ не"), or up to two characters ("@ 不会"), which can break after.
export const AT_WORD = /@ ?(?:(?:(?!\p{Script=Han})[\p{L}\p{M}])+|[^\s\p{P}]{1,2})/u;

// Whether a line names media with @: a label, a removed one, or a character present in the list.
export function namesMedia(text, rows) {
    return new RegExp(LABEL.source).test(text) || REMOVED.some(word => text.includes(word))
        || mentionRanges(text, castInRows(rows)).length > 0;
}

/**
 * The media one line takes and its text with the labels numbered for that media.
 * `rows` is the media list as the request carries it. Returns {text, rows, named, problem}: `named` is false for a line
 * that names no media (it keeps every row and its text), `problem` is {label, off} for a label with no media that is
 * on (`off`: it is the label of a row that is turned off), {removed: true} for a label whose media was removed, else null.
 */
export function lineMedia(text, rows) {
    text = String(text ?? ''); rows = Array.isArray(rows) ? rows : [];
    if (!namesMedia(text, rows)) return {text, rows, named: false, problem: null};
    if (REMOVED.some(word => text.includes(word))) return {text, rows, named: true, problem: {removed: true}};
    const labels = labelsOf(rows), people = castInRows(rows);
    // Where the line names each row: a label names its row, a character names every row of that character.
    const firstAt = new Map();
    const name = (index, at) => { if (!firstAt.has(index)) firstAt.set(index, at); };
    for (const match of text.matchAll(new RegExp(LABEL.source, 'g'))) {
        const index = labels.get(match[0]);
        if (index === undefined) {
            const was = labelsOf(rows, {off: true}).get(match[0]);
            return {text, rows, named: true, problem: {label: match[0], off: was !== undefined && !isOn(rows[was])}};
        }
        name(index, match.index);
    }
    for (const range of mentionRanges(text, people)) {
        const person = people.find(p => (p.handle ?? p.name) === range.name);
        for (const index of person ? [...person.rows, ...(person.voice !== undefined ? [person.voice] : [])] : []) name(index, range.start);
    }
    // Frames the prompt does not name stay; the named references follow in the order the line names them (a
    // character's rows in list order).
    const named = [...firstAt.entries()].sort((a, b) => a[1] - b[1] || a[0] - b[0]).map(([index]) => index);
    const kept = rows.filter(row => isOn(row) && row.role !== 'reference');
    const taken = [...kept, ...named.map(index => rows[index])];
    // The same media numbered in the line's own list.
    const now = labelsOf(taken), renamed = new Map();
    for (const [label, index] of labels) {
        const at = taken.indexOf(rows[index]);
        if (at < 0) continue;
        for (const [next, place] of now) if (place === at) renamed.set(label, next);
    }
    return {text: text.replace(new RegExp(LABEL.source, 'g'), label => renamed.get(label) ?? label), rows: taken, named: true, problem: null};
}

/**
 * Every line of a batch: [{text, rows, named, problem}] per line, plus `whole`: true when the media also has references
 * from connected nodes, which the request carries outside the list and cannot be split by line (then every line keeps
 * all media and its text as written, and `note` says so when a line names media).
 */
export function batchMedia(lines, rows, {connected = false} = {}) {
    rows = Array.isArray(rows) ? rows : [];
    if (connected) {
        const note = lines.some(line => namesMedia(String(line ?? ''), rows));
        return {whole: true, note, lines: lines.map(text => ({text: String(text ?? ''), rows, named: false, problem: null}))};
    }
    return {whole: false, note: false, lines: lines.map(text => lineMedia(text, rows))};
}

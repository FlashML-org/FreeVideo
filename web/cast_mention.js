// @-mentions of library characters in the prompt box.
// While editing, the text keeps the character's name ("@Su Wan"); the character's pictures are ordinary reference rows
// of the media list that carry `cast: {id, name, description}`, and so is the voice clip of a card that has one. When a request is made the names become <Subject N>
// and the subject definitions go in front, the same wording the Agent's drama planner writes (agent/drama.py).
import {MAX_LISTED, MAX_PICTURES_EACH, MAX_REFERENCES, MAX_VOICES} from './model_limits.js';
export {MAX_PICTURES_EACH, MAX_REFERENCES, MAX_VOICES};
// Which of a card's pictures stands for the person after the sheet; the others follow in the card's own order.
// three_quarter stays though new cards no longer get that view: older cards, and cards whose pictures were taken from a
// turning video, carry it; the engine picks the same way (agent/drama.py FACE_ORDER).
export const PICTURE_ORDER = ['face', 'front', 'three_quarter'];

// subjects: [{name, description, pictures: [first, last] | null, audio: number | null}]. This is the one JS place for
// the wording; its Python twin is subject_definitions() and tests/fixtures/subject_definitions.json holds the cases
// both sides must reproduce character for character.
// They are one line, which ends where the first line does: a description typed in several would cut them short.
const oneLine = description => String(description || '').trim().replace(/\.+$/, '').replace(/[ \t]*[\r\n][ \t\r\n]*/g, ' ');
export function subjectDefinitions(subjects) {
    const parts = subjects.map((subject, index) => {
        let text = `<Subject ${index + 1}> is ${subject.name}`;
        const description = oneLine(subject.description);
        text += description ? `: ${description}.` : '.';
        const tags = [];
        if (subject.pictures) {
            // One [first, last] pair, or several when the person's pictures are not side by side.
            const ranges = typeof subject.pictures[0] === 'number' ? [subject.pictures] : subject.pictures;
            const pictures = ranges.map(([a, b]) => a === b ? `<Picture ${a}>` : `<Picture ${a}> to <Picture ${b}>`).join(', ');
            const single = ranges.length === 1 && ranges[0][0] === ranges[0][1];
            tags.push(`${pictures} show${single ? 's' : ''} its appearance`);
        }
        if (subject.audio) tags.push(`<Audio ${subject.audio}> is its voice`);
        if (tags.length) text += ' ' + tags.join('; ') + '.';
        return text;
    });
    return 'subject_definitions: ' + parts.join(' ');
}

const IMAGE = /\.(png|jpe?g|webp|bmp|tiff?)$/i;
const AUDIO = /\.(wav|mp3|flac|ogg|m4a|aac|opus)$/i;
const enabled = row => row && row.enabled !== false;
// The number H3 gives each reference sound: audio files and voice-only videos in list order (media_encoding numbers
// <Audio N> per kind; a video's own sound has no tag of its own).
function audioNumbers(rows) {
    const numbers = new Map();
    rows.forEach((row, index) => {
        if (enabled(row) && row.role === 'reference' && (AUDIO.test(row.file || '') || (row.voice_only === true && !IMAGE.test(row.file || '')))) numbers.set(index, numbers.size + 1);
    });
    return numbers;
}
// The voice clip a person's card holds (the cast library keeps a 2–15 s WAV); places and objects have none.
const voiceClip = card => card?.kind === 'setting' || card?.kind === 'prop' ? null
    : AUDIO.test(card?.voice?.clip?.file || '') ? card.voice.clip.file : null;
// The number H3 gives each reference picture: images in list order (connected inputs come after the list).
// A part that continues a video numbers them the same way: it carries every one of them.
function pictureNumbers(rows) {
    const picked = [];
    rows.forEach((row, index) => {
        if (enabled(row) && row.role === 'reference' && IMAGE.test(row.file || '')) picked.push(index);
    });
    return new Map(picked.map((index, at) => [index, at + 1]));
}

// The characters present in the media list, in list order, with the rows that carry each one's pictures.
export function castInRows(rows) {
    const people = new Map();
    (Array.isArray(rows) ? rows : []).forEach((row, index) => {
        if (!enabled(row) || !row.cast?.id || row.role !== 'reference' || !IMAGE.test(row.file || '')) return;
        const name = row.cast.name || '';
        // `handle` is what the text says after the @: the name, or "name (2)" when another present character has the same name.
        const person = people.get(row.cast.id) || {id: row.cast.id, name, handle: row.cast.handle || name, description: row.cast.description || '', ...(typeof row.cast.heard === 'string' ? {heard: row.cast.heard} : {}), setting: row.cast.setting === true, prop: row.cast.prop === true, rows: []};
        person.rows.push(index); people.set(row.cast.id, person);
    });
    // A card's voice rides along as one more reference row; it belongs to a person whose pictures are present.
    (Array.isArray(rows) ? rows : []).forEach((row, index) => {
        const person = enabled(row) && row.role === 'reference' && row.cast?.id && AUDIO.test(row.file || '') ? people.get(row.cast.id) : null;
        if (person && !person.setting && !person.prop && person.voice === undefined) person.voice = index;
    });
    return [...people.values()];
}

// Ids of the characters present in the media list and written in the text, in list order.
export function mentionedIds(text, rows) {
    const people = castInRows(rows), handles = new Set(mentionRanges(String(text ?? ''), people).map(range => range.name));
    return people.filter(person => handles.has(person.handle)).map(person => person.id);
}

const escape = text => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
// Where `@name` of a present character stands in the text; longer names win. An @ after anything starts a mention (the
// same rule as the @ list's, which opens after any character).
export function mentionRanges(text, people) {
    const names = [...new Set(people.map(person => person.handle ?? person.name).filter(Boolean))].sort((a, b) => b.length - a.length);
    if (!names.length || !text.includes('@')) return [];
    // A name written in Latin letters does not end in the middle of a longer word ("@Su Wanda" is not "@Su Wan").
    const whole = name => escape(name) + (/[A-Za-z0-9_]$/.test(name) ? '(?![A-Za-z0-9_])' : '');
    const pattern = new RegExp('@(' + names.map(whole).join('|') + ')', 'gu');
    const ranges = [];
    for (const match of text.matchAll(pattern)) {
        ranges.push({start: match.index, end: match.index + 1 + match[1].length, name: match[1]});
    }
    return ranges;
}

// The prompt a request carries. Characters mentioned in the text are numbered in order of first mention; one whose
// pictures are gone is written as a plain name. `active: false` leaves every name plain too. First and last frames do
// not change the numbers: next to references they go after them as guides the prompt does not name (a Mac engine refuses
// the combination with its own message). A part that continues a video (`continued`) numbers them the same way and
// carries no voices.
export function expandCast(text, rows, {active = true, continued = false} = {}) {
    text = String(text ?? '');
    const list = Array.isArray(rows) ? rows : [];
    const people = castInRows(list);
    const ranges = mentionRanges(text, people);
    if (!ranges.length) return {text, subjects: []};
    const placed = [], placedProps = [];
    const numbers = pictureNumbers(list);
    const order = [];
    let result = '', at = 0;
    for (const range of ranges) {
        result += text.slice(at, range.start); at = range.end;
        const person = people.find(p => (p.handle ?? p.name) === range.name);
        if (person?.setting) {
            // A scene is not a subject: its name stays in the sentence and one line says which pictures show the place.
            if (active && !placed.includes(person) && person.rows.some(index => numbers.has(index))) placed.push(person);
            result += person.name; continue;
        }
        if (person?.prop) {
            if (active && !placedProps.includes(person) && person.rows.some(index => numbers.has(index))) placedProps.push(person);
            result += person.name; continue;
        }
        if (!active || !person || !person.rows.some(index => numbers.has(index))) { result += person ? person.name : range.name; continue; }
        let number = order.indexOf(person) + 1;
        if (!number) { order.push(person); number = order.length; }
        result += `<Subject ${number}>`;
    }
    result += text.slice(at);
    const places = placed.map(place => {
        const number = place.rows.map(index => numbers.get(index)).filter(Boolean)[0];
        const description = oneLine(place.description);
        return `setting: ${place.name}${description ? ': ' + description : ''}. <Picture ${number}> shows the place.`;
    });
    const objects = placedProps.map(thing => {
        const number = thing.rows.map(index => numbers.get(index)).filter(Boolean)[0];
        const description = oneLine(thing.description);
        return `prop: ${thing.name}${description ? ': ' + description : ''}. <Picture ${number}> shows the object.`;
    });
    if (!order.length && !places.length && !objects.length) return {text: result, subjects: []};
    // A continued part takes pictures only (continuation.continued_assets), so its people carry no voice, as in the Agent.
    const sounds = continued ? new Map() : audioNumbers(list);
    const subjects = order.map(person => {
        // Consecutive picture numbers make one range; a person whose pictures are apart gets several.
        const ranges = [];
        for (const number of person.rows.map(index => numbers.get(index)).filter(Boolean).sort((a, b) => a - b)) {
            const last = ranges[ranges.length - 1];
            if (last && number === last[1] + 1) last[1] = number; else ranges.push([number, number]);
        }
        const audio = sounds.get(person.voice) ?? null;
        return {name: person.name, handle: person.handle ?? person.name, description: audio ? person.heard ?? person.description : person.description, pictures: ranges, audio};
    });
    const definitions = [...(subjects.length ? [subjectDefinitions(subjects)] : []), ...places, ...objects].join(' ');
    return {text: definitions + '\n\n' + result, subjects};
}

// The rewrite of an expanded prompt, written back with the names the box had: <Subject N> becomes "@handle" of the
// subject expandCast gave that number, and the subject definitions the rewrite opens with are left out, since
// expandCast writes them again from the cards (their picture numbers follow the media list as it is then). A rewrite
// with a number that stands for no one is kept as it came.
export function restoreCast(text, subjects) {
    text = String(text ?? '');
    const handles = (Array.isArray(subjects) ? subjects : []).map(subject => subject.handle ?? subject.name);
    const numbers = [...text.matchAll(/<Subject (\d+)>/g)].map(match => Number(match[1]));
    if (!numbers.length || numbers.some(number => !handles[number - 1])) return text;
    const body = text.replace(/^\s*subject_definitions:(?:[\s\S]*?\n\s*\n(?=[a-z_]+:)|[\s\S]*?\n\s*\n|[\s\S]*$)/, '').trim();
    return (body || text).replace(/<Subject (\d+)>/g, (_, number) => '@' + handles[number - 1]);
}

// The pictures of a card to put in the media list, as the Agent carries them (agent/drama.py person_pictures): the sheet of
// every view (the card's own, else the one the library made), then the face close-up, else the front view. A card with no
// sheet (one picture, or none could be made) carries its face alone.
export function cardPictures(card) {
    const rank = new Map(PICTURE_ORDER.map((label, index) => [label, index]));
    const usable = (card?.images || []).map((image, index) => ({image, index}))
        .filter(({image}) => image?.media?.file && IMAGE.test(image.media.file));
    const views = usable.filter(({image}) => image.label !== 'sheet')
        .sort((a, b) => (rank.get(a.image.label) ?? PICTURE_ORDER.length) - (rank.get(b.image.label) ?? PICTURE_ORDER.length) || a.index - b.index)
        .map(({image}) => image.media.file);
    const sheet = usable.find(({image}) => image.label === 'sheet')?.image.media.file
        || (IMAGE.test(card?.sheet?.file || '') ? card.sheet.file : null);
    if (!sheet) return views.slice(0, 1);
    return [sheet, ...views.slice(0, 1).filter(file => file !== sheet)];
}

// The views the sheet is put together from, best first, and how many (agent/cast.py SHEET_ORDER, SHEET_MAX).
const SHEET_ORDER = ['face', 'front', 'side', 'back', 'three_quarter'], SHEET_MAX = 4;

// Which of a card's pictures take part in a video or a picture, by their labels in the card's order: their places, in that order. A
// character carries its own four-view image and one other, else a sheet of up to four put together from them and one of its own beside
// it (cardPictures); a scene or a prop one. tests/fixtures/cast_pictures_used.json holds the cases that the engine reproduces.
export function usedPictures(kind, labels) {
    const best = (order, rows) => [...rows].sort((a, b) => (order.indexOf(a.label) + 1 || order.length + 1) - (order.indexOf(b.label) + 1 || order.length + 1) || a.index - b.index);
    const rows = labels.map((label, index) => ({label, index})), own = rows.find(row => row.label === 'sheet');
    const alone = best(PICTURE_ORDER, rows.filter(row => row.label !== 'sheet')).slice(0, 1);
    const used = kind !== 'character' ? (own ? [own] : alone) : own ? [own, ...alone] : [...best(SHEET_ORDER, rows).slice(0, SHEET_MAX), ...alone];
    return [...new Set(used.map(row => row.index))].sort((a, b) => a - b);
}

const cardVoices = list => list.filter(row => enabled(row) && row.role === 'reference' && row.cast?.id && AUDIO.test(row.file || '')).length;

// What a mention in the text does not bring along: names of characters whose voice is switched off.
// A continued part takes no voices at all, so it has nothing to say.
export function castLeftOut(text, rows, {continued = false} = {}) {
    const list = Array.isArray(rows) ? rows : [];
    const present = new Set(mentionedIds(text, list));
    const voices = [];
    for (const person of castInRows(list)) {
        if (!present.has(person.id)) continue;
        if (!continued && !person.setting && !person.prop && person.voice === undefined
            && list.some(row => row?.cast?.id === person.id && AUDIO.test(row.file || ''))) voices.push(person.handle);
    }
    return {voices};
}

// Whether a character can be mentioned now; `reason` is the one thing in the way.
// `count` is how many pictures the card would add when only its list row is known; its voice, if any, is one row more
// (a list row says `voice: true`, a full card holds the clip).
export function mentionState(rows, card, count = cardPictures(card).length) {
    const list = Array.isArray(rows) ? rows : [];
    count += count > 0 && card?.kind !== 'setting' && card?.kind !== 'prop' && (card?.voice === true || voiceClip(card)) && cardVoices(list) < MAX_VOICES ? 1 : 0;
    const people = castInRows(list);
    if (people.some(person => person.id === card.id)) return {ok: true, present: true};
    if (list.filter(enabled).length + count > MAX_REFERENCES || list.length + count > MAX_LISTED) return {ok: false, reason: 'full'};
    return {ok: true, present: false};
}

// What the text says after the @ for this card: its name, unless another character in the list already goes by that
// name (the library allows two cards with one name); then "name (2)", "name (3)" … so each @ points at one card.
// `pending` maps ids of characters chosen a moment ago, whose rows have not landed yet, to the handle already typed.
export function mentionHandle(rows, card, pending = new Map()) {
    const people = castInRows(rows), present = people.find(person => person.id === card.id);
    if (present) return present.handle;
    if (pending.has(card.id)) return pending.get(card.id);
    const taken = new Set([...people.map(person => person.handle), ...pending.values()]);
    let handle = card.name, number = 1;
    while (taken.has(handle)) handle = `${card.name} (${++number})`;
    return handle;
}

// What a prompt says of the card beside its pictures (reference_words.py; the server sends it as `told` once that is in use),
// and beside its voice as well when that says less.
export function cardWords(card) {
    const {shown, heard} = card.told || {};
    return {description: shown ?? (card.description || ''), ...(heard === undefined || heard === shown ? {} : {heard})};
}

// The media list with the character's pictures appended together, so one range of picture numbers covers them, and
// then the card's voice clip, which the definitions name as the person's <Audio N> (agent/drama.py cast_references).
export function withCharacter(rows, card, typed = '') {
    const list = Array.isArray(rows) ? rows.map(row => ({...row})) : [];
    if (castInRows(list).some(person => person.id === card.id)) return list;
    const handle = typed || mentionHandle(list, card);
    const cast = {id: card.id, name: card.name, ...cardWords(card), ...(card.kind === 'setting' ? {setting: true} : card.kind === 'prop' ? {prop: true} : {}), ...(handle === card.name ? {} : {handle})};
    const clip = voiceClip(card), heard = cardVoices(list) < MAX_VOICES;
    const pictures = cardPictures(card).slice(0, card.kind === 'prop' ? 1 : undefined).map(file => ({file, role: 'reference', enabled: true, cast}));
    const voice = pictures.length && clip ? [{file: clip, role: 'reference', enabled: heard, cast}] : [];
    return [...list, ...pictures, ...voice];
}

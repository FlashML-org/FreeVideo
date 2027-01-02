// Reuse settings with media: the media list an earlier video was made from, filled back into its Media node. Rows whose
// file is no longer there are left out; the prompt's labels are numbered again for the rows that are filled, and a
// label of a row left out becomes the removed-media word, as the prompt box writes it when a card is removed.
import {labelsOf} from './batch_line_media.js';
import {mediaName} from './media_upload.js';
import {MAX_LISTED} from './model_limits.js';

const LABEL = /<(?:Picture|Video|Audio) \d+>/g;

// The media part of /freevideo/library/prompt's reply ({rows, missing}), or null when it is missing or malformed.
export function savedMedia(value) {
    if (!value || !Array.isArray(value.rows) || value.rows.length > MAX_LISTED || !value.rows.every(row => row && typeof row.file === 'string')) return null;
    const missing = Array.isArray(value.missing) ? value.missing.filter(index => Number.isInteger(index) && index >= 0 && index < value.rows.length) : [];
    return {rows: value.rows, missing: [...new Set(missing)]};
}

/**
 * What filling `media` ({rows, missing}) back with the prompt `text` puts in the panel: {rows, text, missing}, `rows`
 * without those whose file is gone, `text` with its labels numbered for those rows (`removed` in place of a label of a
 * row left out), `missing` the names of the rows left out as their cards show them.
 */
export function mediaToFill(media, text, removed = '[Removed reference]') {
    const gone = new Set(media.missing);
    const rows = media.rows.filter((_, index) => !gone.has(index));
    if (!gone.size) return {rows, text, missing: []};
    const before = labelsOf(media.rows), after = labelsOf(rows), renamed = new Map();
    for (const [label, index] of before) {
        if (gone.has(index)) { renamed.set(label, removed); continue; }
        const at = rows.indexOf(media.rows[index]);
        for (const [next, place] of after) if (place === at) renamed.set(label, next);
    }
    return {rows, text: String(text ?? '').replace(LABEL, label => renamed.get(label) ?? label),
        missing: media.rows.filter((_, index) => gone.has(index)).map(mediaName)};
}

// The receipt of a fill: "Filled in", or how many media files are gone and one of their names. The name comes last, so
// a line too narrow for all of it cuts the name, never the words before it.
export const filledText = (names, t) => filledReceipt(names, t).text;

// A stand-in for the name while the sentence is put together, to find where the name and its quote marks stand.
const MARK = '\ue000';
// Quote marks of any language (and the no-break space French puts inside them) next to the name.
const OPENING = /[\p{Ps}\p{Pi}\p{Pf}"'\u00a0]+$/u, CLOSING = /^[\p{Pe}\p{Pf}\p{Pi}"'\u00a0]+/u;

/**
 * The receipt with its quoted name apart: {text, quoted}, `quoted` [opening marks, name, closing marks] exactly as
 * they stand in `text` (the name as the translation shows it), or null when no name is in it. The notice keeps the
 * three together, so a mark is never left alone on a line, and cuts only the name.
 */
export function filledReceipt(names, t) {
    if (!names.length) return {text: t('Filled in', '已填入'), quoted: null};
    const say = media => names.length === 1
        ? t('Filled in; a file no longer exists: "{media}"', '已填入；1 个素材已不存在：“{media}”', {media})
        : t('Filled in; {total} files no longer exist, such as "{media}"', '已填入；{total} 个素材已不存在，例如“{media}”',
            {media, total: names.length});
    return namedReceipt(say, names[0]);
}

/** The same for any sentence that quotes a name: `say(name)` gives the sentence with it. */
export function namedReceipt(say, name) {
    const text = say(name), shape = say(MARK), at = shape.indexOf(MARK);
    if (at < 0 || shape.indexOf(MARK, at + 1) >= 0) return {text, quoted: null};
    const before = shape.slice(0, at), after = shape.slice(at + 1);
    const open = before.match(OPENING)?.[0] ?? '', close = after.match(CLOSING)?.[0] ?? '';
    const start = before.length - open.length, end = text.length - (after.length - close.length);
    // The words around the name read the same with any name; otherwise the receipt is shown as plain text.
    if (end - start <= open.length + close.length || text.slice(0, start) !== shape.slice(0, start)
        || text.slice(end) !== shape.slice(shape.length - (after.length - close.length))) return {text, quoted: null};
    return {text, quoted: [open, text.slice(start + open.length, end - close.length), close]};
}

// Whether undoing the fill of `saved` gives back something: it changed the panel, which held a prompt, or held media
// that the fill replaced (a video that kept no list leaves the media as it is).
export const undoable = (saved, before, changed) => changed
    && (Boolean(String(before.text ?? '').trim()) || (saved.media != null && Boolean(before.media?.rows?.length)));

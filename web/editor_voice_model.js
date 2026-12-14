// Dubbing lines of a chosen stretch of speech: which lines the user changed, what the bar says about them and which
// ones did not fit. Pure helpers; the server does the recognition and the dubbing.
import {FPS} from './editor_model.js';

export const SPEECH_TRACKS = ['a1', 'a4'];
const NBSP = ' ';
const clean = value => String(value ?? '').trim();
const end = clip => clip.start + clip.frames;
// A line said in a voice of the edit (the generation bar's new lines): on the recording track it is dubbed like speech.
export const isSaidLine = clip => clip?.source?.kind === 'generated' && /^freevideo-voice\//.test(clip.source.id);

// What a chosen stretch asks to be dubbed: a sound clip of the original sound (or its separated voice), whole or the
// part a stretch covers, in seconds from the clip's start. Null for anything else.
export function voiceTarget(record, selection) {
    if (!selection) return null;
    let track, clip, from, to;
    if (selection.kind === 'clip') {
        // A sound clip is chosen together with the picture it is linked to; exactly one speech clip may be among them.
        // Choosing a picture clip (which brings its linked sound along) is not choosing the voice.
        if (record.tracks.some(row => row.kind !== 'audio' && row.clips.some(value => selection.ids.includes(value.id)))) return null;
        const found = record.tracks.filter(row => SPEECH_TRACKS.includes(row.id) || row.id === 'a3').flatMap(row => row.clips.filter(value => selection.ids.includes(value.id)).map(value => [row, value]));
        if (found.length !== 1 || !found[0][1].source || found[0][0].id === 'a3' && !isSaidLine(found[0][1])) return null;
        [track, clip] = found[0];
        from = 0; to = clip.frames;
    } else if (selection.kind === 'range') {
        if (selection.tracks?.length !== 1 || !SPEECH_TRACKS.includes(selection.tracks[0]) && selection.tracks[0] !== 'a3') return null;
        track = record.tracks.find(row => row.id === selection.tracks[0]);
        clip = track?.clips.find(value => value.source && value.start <= selection.start && end(value) >= selection.start + selection.frames
            && (track.id !== 'a3' || isSaidLine(value)));
        if (!clip) return null;
        from = selection.start - clip.start; to = from + selection.frames;
    } else return null;
    return {clipId: clip.id, track: track.id, separated: track.id !== 'a1', start: from / FPS, end: to / FPS, clip};
}

// The lines whose text differs from the recognised one; spaces at the ends do not count.
export const changedLines = (lines, texts) => lines.filter(line => clean(texts.get(line.id) ?? line.text) !== clean(line.text));

// A line with no words (emptied, or spaces only): dubbing takes the original voice out of it and leaves the stretch silent.
export const isBlank = text => !clean(text);

// Words typed into one reading of a stretch, put into another: each goes to the line it shares the most time with.
// Null when some have no line there, or two want the same one. With `anyway` (Redub was pressed) they go to the line
// nearest in time, after what that line was already given; `moved` says that happened, and `lost` that a line emptied to
// silence it is not silenced in this reading.
export function carryOver(edits, lines, anyway = false) {
    const placed = new Map();
    let moved = false, lost = false;
    for (const edit of edits) {
        let best = null, most = -Infinity;
        // Without any shared time the number is the gap, below zero: the largest is the nearest line.
        for (const line of lines) {
            const shared = Math.min(edit.end, line.end) - Math.max(edit.start, line.start);
            if (shared > most) { best = line; most = shared; }
        }
        const held = best && placed.get(best.id);
        if (most <= 0 || held) {
            if (!anyway || !best) return null;
            // A line emptied to silence it has no words to move, and must not silence another.
            if (isBlank(edit.text)) { lost ||= !(most > 0 && isBlank(held.text)); continue; }
            moved = true;
            lost ||= !!held && isBlank(held.text);
        }
        placed.set(best.id, held && !isBlank(held.text) ? {text: `${held.text} ${edit.text}`} : edit);
    }
    return {placed, moved, lost};
}

// Only a recognition the service no longer keeps, or lines that do not belong to it, are cured by recognising the stretch
// again; a refused text of the user's is not. The refusal names its fields (`paths`, from the service's details rows); the
// message starts with the field too, but is only read when the rows were not given.
const LOST = /^\/(recognition|lines(\/\d+\/(id|start|end|original_text))?)$/;
export const recognitionLost = error => error?.code === 'invalid_request'
    && (error.paths?.length ? error.paths.some(path => LOST.test(path)) : /^\/(recognition|lines(\/\d+\/(id|start|end|original_text))?)(:| must )/.test(String(error.detail || '')));

// Seconds as the bar shows them: m:ss.
export const clockText = seconds => { const whole = Math.max(0, Math.floor(seconds)); return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`; };

// The button names what it does; the time is not shown: the figure the service has is the new sentence's length, not the wait.
export function redubLabel(count, t) {
    if (!count) return t('Redub', '重新配音');
    return count === 1 ? t('Redub 1 line', '重新配音 1 句') : t('Redub {count} lines', '重新配音 {count} 句', { count });
}

// One line needs no number; the time only once the service has given one.
export const dubbingText = (index, count, seconds, t) => {
    const time = Number.isFinite(seconds) ? ` · ${t('about {seconds}\u00a0s', '约 {seconds}\u00a0秒', { seconds: Math.max(1, Math.ceil(seconds)) })}` : '';
    return count > 1 ? t('Dubbing · line {index} of {count}{time}', '正在配音 · 第 {index}/{count} 句{time}', { index, count, time })
        : t('Dubbing{time}', '正在配音{time}', { time });
};

// "2.6 s too long. Original voice kept.": one decimal, never "0.0". Without a way to shorten it, the row says what to do.
export const overrunText = (seconds, t, canShorten = true) => {
    const value = Math.max(0.1, Math.round(seconds * 10) / 10).toFixed(1);
    return canShorten ? t('{value}{NBSP}s too long. Original voice kept.', '超出 {value}{NBSP}秒，已保留原声', { value, NBSP })
        : t('{value}{NBSP}s too long. Original voice kept. Shorten this line.', '超出 {value}{NBSP}秒，已保留原声。请缩短这句。', { value, NBSP });
};

export const failedText = (count, t) => count === 1
    ? t('1 line could not be dubbed. Redub it.', '有 1 句无法配音，请重新配音。')
    : t('{count} lines could not be dubbed. Redub them.', '有 {count} 句无法配音，请重新配音。', { count });

// What a result says about each line it dubbed: kept the original voice because it did not fit, failed, or placed.
export function lineResults(result) {
    const out = new Map();
    // A line the run was stopped before is simply not dubbed: no mark.
    for (const line of (result?.lines || []).filter(value => value.code !== 'cancelled')) out.set(line.id, line.code ? {state: 'failed', code: line.code}
        : line.replaced === false ? {state: 'kept', overrun: line.overrun || 0}
        : {state: 'placed', overrun: 0, short: line.warning === 'too_short', silent: !!line.silent});
    return out;
}

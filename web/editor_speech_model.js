// A text read aloud, on the timeline: where it goes, the strip that waits for its sound, and the sound put in place or
// changed for a new reading of the same strip. Pure edits on the project record. The strip is a clip of a row where words
// are said (editor_narration_model.js), which waits and is followed as a narrated line is; its voice stays with it, for
// when it is chosen again.
import * as model from './editor_model.js';
import {FPS} from './editor_model.js';
import {percent, maxFrames} from './editor_speed_model.js';
import {MAX_LINE_TEXT, RECORDING_TRACK, isNarrationPart, narrationTrack, withRecordingTrack} from './editor_narration_model.js';

export const MAX_SPEECH_TEXT = MAX_LINE_TEXT;
export const SPEECH_VOICE = /^(?:clip|import|character|builtin):[A-Za-z0-9_-]{1,80}$/;
const fail = code => { throw new model.EditError(code); };
const end = clip => clip.start + clip.frames;
const byStart = (a, b) => a.start - b.start;
const rowOf = (record, id) => record.tracks.find(track => track.kind === 'audio' && track.clips.some(clip => clip.id === id)) || null;
const clipOf = (record, id) => rowOf(record, id)?.clips.find(clip => clip.id === id) || null;

/** Something a voice can say (dubbing/speech.py WORD): a letter or a digit, not dashes alone. */
export const sayable = text => /[\p{L}\p{N}]/u.test(text);
/** The strip of a text read aloud; a narrated line still without its sound is one too, read in whole from here on. */
export function speechClip(record, id) {
    const clip = clipOf(record, id);
    return clip && (clip.speech || isNarrationPart(record, clip)) ? clip : null;
}
// Length of a strip that has no sound yet: about as long as the words take.
export function speechFrames(text) {
    const wide = (text.match(/[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]/g) || []).length;
    const rest = text.replace(/[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]/g, '').replace(/\s+/g, ' ').trim().length;
    return Math.max(FPS, Math.round((wide / 4.5 + rest / 14.5) * FPS));
}
// The first place from `from` on where `frames` fit between the clips.
function room(clips, from, frames) {
    let at = from;
    for (const clip of [...clips].sort(byStart)) {
        if (end(clip) <= at) continue;
        if (clip.start >= at + frames) break;
        at = end(clip);
    }
    return at;
}
/** Where the words would go now: the row words are said on, and the first free place there from `frame`. */
export function speechPlace(record, frame, text = '') {
    if (!Number.isSafeInteger(frame) || frame < 0) fail('range');
    const id = narrationTrack(record), track = record.tracks.find(row => row.id === id), frames = speechFrames(text);
    return {track: id, start: room(track?.clips || [], frame, frames), frames, locked: !!track?.locked};
}
function words(text, voice) {
    if (typeof text !== 'string' || !sayable(text) || text.length > MAX_SPEECH_TEXT) fail('text');
    if (typeof voice !== 'string' || !SPEECH_VOICE.test(voice)) fail('voice');
    return {text: text.trim(), speech: {voice}};
}
// The strip that waits for its sound, at the first free place from `frame`. The row is added when missing.
export function planSpeech(record, {frame, text, voice}) {
    const said = words(text, voice), place = speechPlace(record, frame, text);
    if (place.locked) fail('locked');
    const next = model.serialize(place.track === RECORDING_TRACK ? withRecordingTrack(record) : record);
    const track = next.tracks.find(row => row.id === place.track), id = `c${++next.serial}`;
    track.clips.push({id, start: place.start, frames: place.frames, in: 0, length: place.frames, source: null, link: null, part: null, pending: 'draft',
        reason: null, job: null, extend: false, versions: [], volume: 1, ...said});
    track.clips.sort(byStart);
    return {record: model.parse(next), id};
}
// A strip that never got its sound (stopped, failed, or left by a page that was closed) waits again, with the words and voice given.
export function remakeSpeech(record, id, {text, voice}) {
    const said = words(text, voice), next = model.serialize(record), track = rowOf(next, id), clip = clipOf(next, id);
    if (!clip || clip.source) return model.parse(record);
    if (['queued', 'running'].includes(clip.pending)) fail('busy');
    const others = track.clips.filter(item => item !== clip), frames = speechFrames(text);
    Object.assign(clip, said, {frames, length: frames, start: room(others, clip.start, frames), pending: 'draft', reason: null, job: null});
    track.clips.sort(byStart);
    return model.parse(next);
}
// What happens to a strip while it waits for its sound, on whichever row it is by then. `job`: only a strip that waits for that
// one is changed; undefined changes it whatever it waits for.
function waiting(record, id, job, edit) {
    const next = model.serialize(record), clip = clipOf(next, id);
    if (!clip || clip.source || clip.pending === null || (job !== undefined && clip.job !== job)) return model.parse(record);
    edit(clip);
    return model.parse(next);
}
/** The job was accepted. */
export function assignSpeech(record, id, job) {
    if (typeof job !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(job)) fail('job');
    return waiting(record, id, undefined, clip => { Object.assign(clip, {job, pending: 'queued', reason: null}); });
}
export const speechProgress = (record, id, job, running) => waiting(record, id, job, clip => { clip.pending = running ? 'running' : 'queued'; });
/** It was not made: stopped, or for a reason, which the edit keeps. The strip stays with its words. */
export const failSpeech = (record, id, job, reason) => waiting(record, id, job, clip => {
    Object.assign(clip, reason === 'cancelled' ? {pending: 'stopped', reason: null} : {pending: 'failed', reason: /^[a-z_]{1,80}$/.test(reason) ? reason : 'voice_failed'});
});
const madeOf = ({source, frames}) => {
    const path = typeof source === 'string' && source.startsWith('generated:') ? source.slice(10) : '';
    if (!path || !Number.isSafeInteger(frames) || frames < 1) fail('source');
    return {source: {kind: 'generated', id: path}, in: 0, length: frames};
};
// The sound is made: the strip takes its length. Longer than was thought, and with a sound right after it, it goes to the
// first place where it fits; the strips behind it that still wait for theirs make room, as nothing of them is placed yet.
export function finishSpeech(record, id, job, result) {
    const made = madeOf(result), next = model.serialize(record), track = rowOf(next, id), clip = clipOf(next, id);
    if (!clip || clip.source || clip.pending === null || (job !== undefined && clip.job !== job)) return model.parse(record);
    const waiting = track.clips.filter(item => item !== clip && !item.source && item.speech && item.start >= clip.start).sort(byStart);
    const placed = track.clips.filter(item => item !== clip && !waiting.includes(item));
    Object.assign(clip, made, {frames: made.length, start: room(placed, clip.start, made.length), pending: null, reason: null, job: null});
    placed.push(clip);
    for (const item of waiting) { item.start = room(placed, item.start, item.frames); placed.push(item); }
    track.clips = placed.sort(byStart);
    return model.parse(next);
}
// The same strip read again: its new sound takes the place of the old one, with the volume, fades and speed set on it. Where
// the longer sound would meet another, nothing is moved or covered: the strip goes to a row below that is free there, and
// only when there is none to the first free place behind.
export function replaceSpeech(record, id, {text, voice, ...result}) {
    const said = words(text, voice), made = madeOf(result), old = clipOf(record, id);
    if (!old?.source) return model.parse(record);
    if (rowOf(record, id).locked) fail('locked');
    const p = percent(old), frames = maxFrames(made.length, p);
    const free = (row, start) => !row.locked && !row.clips.some(clip => clip.id !== id && clip.start < start + frames && end(clip) > start);
    let next = record, home = rowOf(record, id).id;
    if (!free(rowOf(record, id), old.start)) {
        for (const other of ['a2', RECORDING_TRACK, 'a1']) {
            if (other === home) continue;
            const row = record.tracks.find(track => track.id === other);
            if (row ? !free(row, old.start) : other !== 'a2') continue;
            if (!row) next = model.addAudioTrack(record);
            home = other; break;
        }
    }
    next = model.serialize(next);
    const from = rowOf(next, id), clip = clipOf(next, id), to = next.tracks.find(track => track.id === home);
    for (const mate of next.tracks.flatMap(track => track.clips)) if (mate.link === id) mate.link = null;
    for (const name of ['speed_phase', 'speed_source_frames', 'splice', 'crossfade', 'target_frames', 'made_text']) delete clip[name];
    Object.assign(clip, said, made, {link: null, frames, pending: null, reason: null, job: null}, p === 100 ? {} : {speed_source_frames: made.length});
    from.clips = from.clips.filter(item => item !== clip);
    clip.start = room(to.clips, clip.start, frames);
    to.clips.push(clip);
    to.clips.sort(byStart);
    return model.parse(next);
}
/** Taken out again: a strip stopped before it had a sound. */
export function dropSpeech(record, id) {
    const next = model.serialize(record), track = rowOf(next, id), clip = clipOf(next, id);
    if (!clip || clip.source) return model.parse(record);
    track.clips = track.clips.filter(item => item !== clip);
    return model.parse(next);
}
/** The strips still waiting for a job after the page opens again. */
export const speechJobs = record => record.tracks.filter(track => track.kind === 'audio').flatMap(track => track.clips)
    .filter(clip => clip.speech && !clip.source && clip.job && ['queued', 'running'].includes(clip.pending)).map(clip => ({id: clip.id, job: clip.job}));

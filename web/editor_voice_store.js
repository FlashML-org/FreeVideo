// The dubbing calls of the editor page, through the engine's agent routes like the sound separation: each one is a job
// read until it ends. The job leaves the project alone (lay: false); the page puts the new sound in itself, so its own
// saves never clash with the job and the change can be undone.
import {acceptAgentJob, agentGet, agentPost, cancelAgentJob, readAgentJob, retryAgentPost} from './agent_session.js';
import {randomUUID} from './random_id.js';

const ROOT = '/freevideo/agent/v1';
const ACTIVE = ['waiting', 'queued', 'running', 'cancelling'];
const detail = progress => { try { return JSON.parse(progress?.detail || 'null') || {}; } catch { return {}; } };
// `paths` are the fields the service refused (its details rows), for what a page decides from the field rather than from the wording.
export const failure = (value, fallback) => Object.assign(new Error(value?.code || value?.error?.code || fallback), {code: value?.code || value?.error?.code || fallback, detail: String(value?.message || value?.error?.message || ''),
    cause: value?.cause || value?.error?.cause || null,    // what of it was wrong, where one code stands for several
    exception: value?.exception || value?.error?.exception || null,    // the name of an error nobody foresaw, for the page's sentence
    paths: (value?.details || value?.error?.details || []).map(row => String(row?.path || '')).filter(Boolean)});

// What the engine offers for changing a voice: `ready` once the dubbing model is there, `install` where this machine could
// change a voice but the model is still to be downloaded.
export async function voiceFeatures(api) {
    try {
        const response = await agentGet(api, ROOT);
        if (!response.ok) return {ready: false, install: false, unknown: true};
        const features = (await response.json())?.features;
        // The same answer says whether export can make 48/60 fps (it needs the graphics card), and whether an area can be
        // redrawn (`redraw`; not on a Mac yet, and only a plain no takes the key away).
        // `later`: a Windows on Arm computer, for which the dubbing runtime is not published yet.
        return {ready: !!features?.['projects.voice'], install: !!features?.['projects.voice.install'], later: !!features?.['projects.voice.later'],
            exportFps: !!features?.['projects.export.fps'], redraw: features?.['projects.redraw_area'] !== false};
    } catch { return {ready: false, install: false, unknown: true}; }
}

export async function voiceAvailable(api) { return (await voiceFeatures(api)).ready; }

export function createVoiceStore({api, state, queue}) {
    let running = null;
    const uuid = () => randomUUID();
    const path = name => `${ROOT}/projects/${encodeURIComponent(state.record.id)}/voice/${name}`;
    const selection = found => ({clip_id: found.clipId, start: found.start, end: found.end});
    async function saved() {
        // A change made a moment ago is queued after its own event; let it be seen before asking.
        for (let round = 0; round < 3; round++) { await new Promise(resolve => setTimeout(resolve, 0)); await queue.flush(); if (!queue.dirty) break; }
        if (queue.dirty || !state.record.id) throw failure(null, 'unsaved');
    }
    // `own` keeps the job to itself: a new line said meanwhile is stopped on its own, never by the redub's Cancel.
    async function job(name, body, progress = () => {}, own = null) {
        const tool = own || (running = {job: null});
        try {
            await saved();
            if (tool.cancelled) throw failure(null, 'cancelled');
            const project = state.record.id;
            const response = await retryAgentPost(api, path(name), {revision: state.record.revision, ...body, ref: uuid()});
            const answer = await response?.json().catch(() => null);
            let current = answer?.job || answer?.jobs?.[0];
            if (!response?.ok || !current?.id) throw failure(answer, 'voice_failed');
            acceptAgentJob(api, tool, current.id);
            while (ACTIVE.includes(current.status)) {
                progress({phase: current.progress?.phase, status: current.status, ...detail(current.progress)});
                current = await readAgentJob(api, tool.job, {stopped: () => state.record.id !== project});
                if (state.record.id !== project) throw failure(null, 'project_changed');
            }
            if (current.status === 'succeeded' || (current.status === 'cancelled' && current.result)) return current.result;
            throw failure(current.error, current.status === 'cancelled' ? 'cancelled' : 'voice_failed');
        } finally { if (running === tool) running = null; }
    }
    async function sync(name, body) {
        const response = await agentPost(api, path(name), body);
        const answer = await response.json().catch(() => null);
        if (!response.ok) throw failure(answer, 'voice_failed');
        return answer;
    }
    return {
        // `own` and `progress`: a page that reads several stretches stops each by itself and says which one still waits.
        lines: ({found, language, own = null, progress}) => job('lines', {selection: selection(found), ...(language ? {language} : {})}, progress, own),
        estimate: ({lines}) => sync('estimate', {lines}),
        replace: ({found, lines, recognition, progress, own = null}) => job('replace', {selection: selection(found), lines, recognition, lay: false}, info => {
            if (info.phase === 'dubbing') progress({index: info.index, count: info.count, line: info.line, remaining_seconds: info.remaining_seconds});
        }, own),
        shorten: ({line, target_seconds}) => sync('shorten', {line, target_seconds}),
        cancel: () => { if (running) void cancelAgentJob(api, running); },
        // The lines of a whole sound clip, for the voices a new line can be said in; stopped on its own.
        hear: ({found, own}) => job('lines', {selection: selection(found)}, undefined, own),
        // A new line in the voice of a sound clip of the edit, `seconds` long, or without `seconds` a text read aloud, as long as
        // it takes, in the voice of a clip, a file, a character or one that comes with FreeVideo; `own.job` is the job once it is accepted, and
        // `own.cancelled` set before that stops it as soon as it is.
        say: ({text, seconds, reference, own, progress = () => {}}) => job('say', {text, seconds, voice: {reference}}, info => progress(info), own),
        // The same job read again after the page opened anew.
        follow: async (id, progress = () => {}) => {
            for (;;) {
                const current = await readAgentJob(api, id);
                if (!ACTIVE.includes(current.status)) {
                    if (current.status === 'succeeded') return current.result;
                    throw failure(current.error, current.status === 'cancelled' ? 'cancelled' : 'voice_failed');
                }
                progress({phase: current.progress?.phase, status: current.status, ...detail(current.progress)});
            }
        },
        stop: id => agentPost(api, `${ROOT}/jobs/${encodeURIComponent(id)}/cancel`, {}).catch(() => {}),
    };
}

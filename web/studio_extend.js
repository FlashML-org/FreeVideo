import {continuationUpscale} from './sampling_effort.js';
import {fileState} from './output_download.js';
export const EXTEND_PROPERTY = 'freevideo_extend';
export const EXTEND_TEXT = Object.freeze({
    action: ['Extend', '接着生成'],
    source: ['Extends this video', '接在这条视频后面'],
    remove: ['Remove', '移除'],
    prompt: ['Prompt', '提示词'],
    unavailable: ['Video unavailable', '视频不可用'],
    unchecked: ['Could not check the video', '未能检查视频'],
});
export const extendText = (t, key) => t(...EXTEND_TEXT[key]);

// Only the legacy in-studio continuation entry waits for a joined whole video.
// Result cards and Creations continue on the editor timeline independently.
export const EXTEND_ENTRY_OPEN = false;
export function canExtend(record) {
    return Boolean(record?.video && /\.mp4$/i.test(record.video) && !record.preview
        && record.has_video !== false && !['image', 'audio'].includes(record.kind)
        && record.exists !== false && record.missing !== true);
}

export function extendVideoURL(record) {
    const split = record.video.lastIndexOf('/');
    return '/view?' + new URLSearchParams({filename: record.video.slice(split + 1),
        subfolder: split < 0 ? '' : record.video.slice(0, split), type: 'output'});
}

// 'ok', 'missing' or 'unknown', as fileState reports them.
export async function extendSourceState(api, record) {
    if (!canExtend(record)) return 'missing';
    return fileState(api, extendVideoURL(record));
}

export async function extendSourceExists(api, record) {
    return await extendSourceState(api, record) === 'ok';
}

// What a continuation says when its source video is not 'ok'.
export const extendSourceProblem = (t, state) => extendText(t, state === 'missing' ? 'unavailable' : 'unchecked');

export const videoUnavailableText = t => t('This video cannot be opened. If you moved the file, refresh the page.',
    '无法打开视频。如果移动过文件，请刷新页面。');

export async function readExtendRecord(api, record) {
    if (record.geometry?.width && record.geometry?.height && (record.geometry.seconds || record.geometry.frames)) return record;
    let before = null;
    do {
        const query = new URLSearchParams({limit: '48'}); if (before) query.set('before', before);
        const response = await api.fetchApi('/freevideo/library?' + query);
        if (!response.ok) return record;
        const page = await response.json(), saved = page.items?.find(row => row.video === record.video);
        if (saved) return saved;
        before = page.next;
    } while (before);
    return record;
}

export function createExtendState(node, read, write) {
    const keys = ['width', 'height', 'seconds', 'two_pass', 'preview', 'base_steps', 'refine_steps', 'step_cache', 'upscale_factor'];
    return {
        get source() { return node.properties?.[EXTEND_PROPERTY]?.source || null; },
        enter(record) {
            const g = record.geometry || {};
            let seconds = record.continuation?.new_frames ? record.continuation.new_frames / (g.fps || 24)
                : g.seconds || g.frames / (g.fps || 24);
            if (!canExtend(record) || ![g.width, g.height, seconds].every(n => Number.isFinite(n) && n > 0)) return false;
            node.properties ||= {};
            const previous = node.properties[EXTEND_PROPERTY]?.previous || {
                values: Object.fromEntries(keys.map(key => [key, read(key)])),
                aspect: node.properties.freevideo_aspect, pixels: node.properties.freevideo_pixels,
                seconds: node.properties.freevideo_seconds,
            };
            // Whole milliseconds, never rounded up past the frame count.
            seconds = Math.floor(seconds * 1000 + 1e-6) / 1000;
            const source = structuredClone(record); source.geometry = {...g, seconds};
            node.properties[EXTEND_PROPERTY] = {source, previous};
            const v = previous.values;
            for (const [key, value] of Object.entries({width: g.width, height: g.height,
                seconds: Math.min(60, seconds), text: '', preview: false,
                // A continuation always runs two passes, 8 + 3 steps, no step cache: Light, or Medium when that is the level.
                two_pass: true, base_steps: 8, refine_steps: 3, step_cache: 'none',
                ...(v.upscale_factor !== undefined
                    ? {upscale_factor: continuationUpscale(v.base_steps, v.two_pass, v.refine_steps, v.step_cache, v.upscale_factor)} : {})})) write(key, value);
            node.properties.freevideo_seconds = seconds;
            node.properties.freevideo_aspect = 'custom';
            node.properties.freevideo_pixels = g.width * g.height / 1024 ** 2;
            return true;
        },
        remove() {
            const previous = node.properties?.[EXTEND_PROPERTY]?.previous;
            if (!previous) return;
            delete node.properties[EXTEND_PROPERTY];
            for (const [key, value] of Object.entries(previous.values)) if (value !== undefined) write(key, value);
            for (const [key, value] of Object.entries({freevideo_aspect: previous.aspect,
                freevideo_pixels: previous.pixels, freevideo_seconds: previous.seconds})) {
                if (value === undefined) delete node.properties[key]; else node.properties[key] = value;
            }
        },
    };
}

export function extendSnapshot(snapshot, node, source, {multiple = false} = {}) {
    if (!source) return snapshot;
    const copy = structuredClone(snapshot), inputs = copy.output[String(node)].inputs;
    inputs.width = source.geometry.width; inputs.height = source.geometry.height;
    const factor = continuationUpscale(inputs.base_steps ?? 8, inputs.two_pass, inputs.refine_steps ?? 3, inputs.step_cache, inputs.upscale_factor);
    inputs.preview = false; inputs.refine_from = ''; inputs.two_pass = true;
    if ('fast_mode' in inputs) inputs.fast_mode = 'none';
    for (const [key, value] of [['base_steps', 8], ['refine_steps', 3], ['step_cache', 'none'], ['upscale_factor', factor]]) if (key in inputs) inputs[key] = value;
    // A continuation takes no first or last frame and no pre-encoded conditioning.
    for (const key of ['first', 'last', 'conditioning']) delete inputs[key];
    if (multiple) delete inputs.continue_from; else inputs.continue_from = source.video;
    // The predecessor's tail replaces the draft's first frame.
    const media = copy.output[String(inputs.media?.[0])];
    if (media?.class_type === 'FreeVideoMedia') {
        // The continuation's own last frames stand in for connected media; the panel's pictures (characters, references)
        // go with it, all of the reference images (comfy_assets.continued_assets).
        for (const key of Object.keys(media.inputs)) if (key !== 'assets') delete media.inputs[key];
    }
    return copy;
}

// Seek the actual video tail; the library thumbnail is its first frame. The sound often ends a few milliseconds after the
// picture, so the last frame may come before the time counted from the file's length: each frame of the last moments is drawn
// as it comes, a later one over an earlier one, and a frame from anywhere else in the video never is.
const TAIL = .5, TAIL_TRIES = 7, LATE_MS = 250;
export function mountExtendThumbnail(image, api, record) {
    const video = document.createElement('video'); video.preload = 'auto'; video.muted = true;
    video.playsInline = true; video.setAttribute('aria-hidden', 'true');
    Object.assign(video.style, {position: 'absolute', width: '1px', height: '1px', opacity: '.01', pointerEvents: 'none'});
    image.parentElement.append(video);
    let over = false, drawn = -1, target = 0, callback = null, again = 0, tries = 0;
    const end = () => {
        if (over) return;
        over = true; clearTimeout(again); video.pause();
        if (callback !== null) video.cancelVideoFrameCallback?.(callback);
        video.onloadedmetadata = video.onseeked = video.onended = null;
        video.removeAttribute('src'); video.load(); video.remove();
    };
    const paint = () => {
        if (over || !video.videoWidth) return;
        const canvas = document.createElement('canvas'); canvas.width = 192;
        canvas.height = Math.round(192 * video.videoHeight / video.videoWidth);
        canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);
        image.src = canvas.toDataURL('image/jpeg', .8);
    };
    const draw = time => { if (time >= target - TAIL && time > drawn) { drawn = time; paint(); } };
    // Standing at the end: that is the last frame. One that is told of a moment later still goes over it.
    const last = () => { clearTimeout(again); paint(); again = setTimeout(end, LATE_MS); };
    const follow = () => {
        callback = video.requestVideoFrameCallback((_now, frame) => {
            if (over) return;
            draw(frame.mediaTime);
            if (frame.mediaTime + .001 >= target) end(); else follow();
        });
    };
    const seek = () => { video.currentTime = Math.max(0, target - tries / 1000); };
    // A busy machine may never deliver the frame: the same place is sought again, each time after a longer wait.
    const wait = () => {
        clearTimeout(again);
        again = setTimeout(() => {
            if (over) return;
            if (++tries < TAIL_TRIES) { wait(); seek(); } else end();
        }, 1000 * 1.5 ** tries);
    };
    video.onloadedmetadata = () => {
        if (!Number.isFinite(video.duration)) return;
        target = Math.max(0, video.duration - 1 / (record.geometry?.fps || 24));
        if (video.requestVideoFrameCallback) follow();
        wait(); seek();
    };
    video.onseeked = () => {
        const still = () => requestAnimationFrame(() => { if (!over && !video.seeking) last(); });
        if (!video.requestVideoFrameCallback) return still();
        // A paused video may not present its newly decoded frame.
        video.play().catch(error => { if (!over && (error?.name === 'NotAllowedError' || tries === TAIL_TRIES - 1)) still(); });
    };
    video.onended = last;      // also where the sound goes on long after the picture
    video.src = api.apiURL(extendVideoURL(record));
    return end;
}

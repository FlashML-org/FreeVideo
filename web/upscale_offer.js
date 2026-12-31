// "Upscale to W × H" on a finished video, three rows: the quick 1.5× size made frame by frame by a small model (first,
// on any card), the detailed 1.5× step that samples again (only when this computer can generate that size and length),
// and the 4K size by the same small model. Each row says about how long it takes on this computer. Menus are built
// synchronously, so answers and times are read ahead and kept per size.
import { capabilityPoints } from './chain_support.js';

// What one step runs, whatever the creation panel is set to (the engine fixes it, work_upscale.PLAN): two passes of
// 8 + 3 steps with a 1.5× learned upscale between them and no step cache. The capabilities reply groups its numbers
// by quality level, so the frames this computer admits for an upscale are read from the level with these steps.
export const UPSCALE_PLAN = Object.freeze({two_pass: true, base_steps: 8, refine_steps: 3, step_cache: null, upscale_factor: 1.5});

// The longest single upscale request at a size, as the planner admits it now; null when it cannot be told.
// `fetchApi` is ComfyUI's api.fetchApi; a reply still being computed is asked again a second later, five times.
export async function admittedFrames(fetchApi, width, height, wait = () => new Promise(done => setTimeout(done, 1000))) {
    for (let tries = 0; tries < 5; tries++) {
        const response = await fetchApi('/freevideo/capabilities?' + new URLSearchParams({width, height}));
        if (!response.ok) return null;
        const reply = await response.json();
        if (reply?.status === 'computing') { await wait(); continue; }
        // A Mac's answer (fast_only, no sizes) is a full one: this step is not made there at any size.
        if (reply?.fast_only === true) return 0;
        return reply && (!reply.status || reply.status === 'ready')
            ? capabilityPoints(reply, {width, height, settings: UPSCALE_PLAN}).maxRequestFrames : null;
    }
    return null;
}

// 1.5× keeps the aspect exactly and lands on the engine's 32-pixel grid only for sides that are multiples of 64.
export function upscaleSize(width, height) {
    if (![width, height].every(n => Number.isSafeInteger(n) && n > 0 && n % 64 === 0)) return null;
    return {width: width * 3 / 2, height: height * 3 / 2};
}

// The work's own picture: finished (not a preview), at any frame rate, of a known length and with its saved request.
export function upscaleSource(row) {
    const g = row?.geometry || {};
    if (!row || row.kind === 'image' || row.preview) return null;
    if (!Number.isSafeInteger(g.frames) || g.frames < 1) return null;
    // One step resamples with the prompt and seed saved with the work: a merged video has neither (4K does not need them).
    if (row.saved_request === false) return null;
    const size = upscaleSize(g.width, g.height);
    return size && {...size, frames: framesOn24(g)};
}

// The step puts the pictures on its 24 fps clock (work_upscale.resample), so its length is the source's seconds times 24,
// not the source's picture count.
function framesOn24(g) {
    const rate = Number.isFinite(g.fps) && g.fps > 0 && g.fps !== 24 ? g.fps : 24;
    return Math.max(1, Math.round(g.frames * 24 / rate));
}

// The 4K size (frame_upscale.size): the long side 3840 and the other side in proportion on an 8-pixel grid, scaled down
// in proportion until the picture has at most 36864 16 × 16 macroblocks (H.264's usual limit); null when that would
// not make the picture larger.
const LONG_SIDE = 3840, MAX_MACROBLOCKS = 36864;
const grid = value => Math.floor(value / 8 + .5) * 8;
export function upscale4kSize(width, height) {
    if (![width, height].every(n => Number.isSafeInteger(n) && n > 0)) return null;
    const longest = Math.max(width, height);
    for (let side = LONG_SIDE; side >= 8; side -= 8) {
        const w = grid(width * side / longest), h = grid(height * side / longest);
        if (Math.min(w, h) >= 8 && Math.ceil(w / 16) * Math.ceil(h / 16) <= MAX_MACROBLOCKS)
            return Math.max(w, h) > longest ? {width: w, height: h} : null;
    }
    return null;
}

// The quick 1.5× size (frame_upscale.fast_size): each side times 1.5 on the 8-pixel grid, the detailed step's size
// wherever that one is offered; null when it would not make the picture larger or passes the 4K size's limit.
export function fastSize(width, height) {
    if (![width, height].every(n => Number.isSafeInteger(n) && n > 0)) return null;
    const w = grid(width * 3 / 2), h = grid(height * 3 / 2);
    // Past the 4K size's picture limit, the 4K row is the largest.
    if (Math.ceil(w / 16) * Math.ceil(h / 16) > MAX_MACROBLOCKS) return null;
    return Math.min(w, h) >= 8 && Math.max(w, h) > Math.max(width, height) ? {width: w, height: h} : null;
}

// A finished video, at any frame rate, the quick size makes larger. Like 4K, nothing is asked first and no saved request is
// needed; every picture keeps its own time (frame_upscale.write).
export function upscaleFastOffer(row) {
    const g = row?.geometry || {};
    if (!row || row.kind === 'image' || row.preview) return null;
    if (!Number.isSafeInteger(g.frames) || g.frames < 1) return null;
    return fastSize(g.width, g.height);
}

// The menu's times for a finished video (seconds or null for fast, detailed and 4k), from /freevideo/upscale-estimate.
// The small model takes every picture (`frames`); the detailed step takes `detailedFrames` on its 24 fps clock.
export async function upscaleTimes(fetchApi, width, height, frames, detailedFrames = frames) {
    const query = new URLSearchParams({width, height, frames});
    if (detailedFrames !== frames) query.set('detailed_frames', detailedFrames);
    const response = await fetchApi('/freevideo/upscale-estimate?' + query);
    if (!response.ok) return null;
    const reply = await response.json();
    return reply?.seconds && typeof reply.seconds === 'object' ? reply.seconds : null;
}

// A finished 24 fps video the 4K size makes larger. The small model runs on any card, so nothing is asked first.
export function upscale4kOffer(row) {
    const g = row?.geometry || {};
    if (!row || row.kind === 'image' || row.preview) return null;
    // Any frame rate: 4K keeps each picture's own time.
    if (!Number.isSafeInteger(g.frames) || g.frames < 1) return null;
    return upscale4kSize(g.width, g.height);
}

// `read(width, height)` resolves to the longest single request in frames at that size, or null when not known;
// `readTimes(width, height, frames, detailedFrames)` to the rows' seconds for a source of that size and length ({fast, detailed, 4k}).
export function createUpscaleOffer(read, readTimes = null) {
    const answers = new Map(), pending = new Map(), times = new Map(), timing = new Map(), old = new Set();
    const key = size => `${size.width}x${size.height}`;
    const timeKey = g => `${g.width}x${g.height}x${g.frames}x${framesOn24(g)}`;
    function ask(store, waiting, name, question, keep) {
        const kept = store.get(name);
        if (store.has(name) && !old.has(kept)) return kept?.value ?? null;
        if (!waiting.has(name)) waiting.set(name, Promise.resolve().then(question).catch(() => null)
            .then(value => { waiting.delete(name); old.delete(kept); store.set(name, {value: keep(value)}); return store.get(name).value; }));
        return waiting.get(name);
    }
    function prepare(rows) {
        const sizes = new Map(), sources = new Map();
        for (const row of rows) {
            const size = upscaleSource(row); if (size) sizes.set(key(size), size);
            const g = row?.geometry || {};
            if (readTimes && upscaleFastOffer(row)) sources.set(timeKey(g), g);
        }
        return Promise.all([
            ...[...sizes].map(([name, size]) => ask(answers, pending, name, () => read(size.width, size.height),
                frames => Number.isSafeInteger(frames) ? frames : null)),
            ...[...sources].map(([name, g]) => ask(times, timing, name, () => readTimes(g.width, g.height, g.frames, framesOn24(g)),
                value => value && typeof value === 'object' ? value : null))]);
    }
    // Seconds this row's kind ('fast', 'detailed', '4k') takes for this work here, or null when not known yet.
    function seconds(row, kind) {
        const value = times.get(timeKey(row?.geometry || {}))?.value?.[kind];
        return Number.isFinite(value) && value > 0 ? value : null;
    }
    // The target size when this work can be upscaled here now; null hides the row.
    function offer(row) {
        const size = upscaleSource(row);
        const frames = size && answers.get(key(size))?.value;
        return size && Number.isSafeInteger(frames) && size.frames <= frames ? {width: size.width, height: size.height} : null;
    }
    // Whether this computer has answered for this work's detailed step (what it said last stands while it is asked again).
    const known = row => { const size = upscaleSource(row); return !size || answers.has(key(size)); };
    // The most frames of its size in one step here; undefined while that is not answered, null when it could not be told.
    const frames = row => { const size = upscaleSource(row); return size ? answers.get(key(size))?.value : undefined; };
    // A change of free memory or engine state can change every answer, and a finished upscale every time.
    const forget = () => { answers.clear(); times.clear(); old.clear(); };
    // The same, for where the rows are read before the new answers are here: what was said last stands until then.
    const renew = () => { for (const kept of [...answers.values(), ...times.values()]) old.add(kept); };
    return {prepare, offer, known, frames, forget, renew, seconds};
}

// The upscale rows of one finished video, the same wherever they are offered (the library's right-click menu, the
// result's "⋯"): one 1.5× step where this computer can make it (`offer`, from createUpscaleOffer), then the 4K size.
// A row whose condition is not met is left out, never shown disabled.
export const UPSCALE_USE = ['Make a larger copy as a new creation', '生成一个更大的新作品，原作品不变'];
// Each row's tip: what it is like, then UPSCALE_USE.
const ROW_USE = {
    fast: ['Quick and sharper; closest to the original. Make a larger copy as a new creation.', '很快，画面更清晰，和原片最接近。生成一个更大的新作品，原作品不变。'],
    detailed: ['Slower and adds more detail; small details may differ from the original. Make a larger copy as a new creation.', '较慢，补出更多细节；小细节可能和原片不同。生成一个更大的新作品，原作品不变。'],
    '4k': ['Upscales to 4K the same way as the first row; a larger file. Make a larger copy as a new creation.', '放大到 4K，做法和第一行相同，文件较大。生成一个更大的新作品，原作品不变。'],
    // Without the detailed row (a merged or imported video), the 4K row says what it is on its own.
    '4k-alone': ['Upscales to 4K; sharper and closest to the original; a larger file. Make a larger copy as a new creation.', '放大到 4K，画面更清晰，和原片最接近；文件较大。生成一个更大的新作品，原作品不变。'],
};

// How long, in one number (menu rows are narrow): under a minute, whole minutes, then half hours. `rate` appends the
// 24 fps the detailed step always writes (or says it alone when the time is not known), for a source at another rate.
// Every text is written out whole so each language's wording is collected as one string.
export function upscaleTime(seconds, rate = false) {
    if (!(Number.isFinite(seconds) && seconds > 0)) return rate ? ['24 fps', '24 帧/秒'] : null;
    if (seconds < 60) return rate ? ['Under 1 min · 24 fps', '不到 1 分钟 · 24 帧/秒'] : ['Under 1 min', '不到 1 分钟'];
    const minutes = Math.round(seconds / 60);
    if (minutes < 60) return rate ? ['About {minutes} min · 24 fps', '约 {minutes} 分钟 · 24 帧/秒', { minutes }] : ['About {minutes} min', '约 {minutes} 分钟', { minutes }];
    const hours = Math.round(seconds / 1800) / 2;
    return rate ? ['About {hours} h · 24 fps', '约 {hours} 小时 · 24 帧/秒', { hours }] : ['About {hours} h', '约 {hours} 小时', { hours }];
}
// The time a way's row says; the detailed one with the 24 fps it writes, for a source at another rate.
const noteOf = (row, offer, kind) => upscaleTime(offer?.seconds?.(row, kind), kind === 'detailed' && (row.geometry?.fps ?? 24) !== 24);

// All three ways for one video, also those that cannot be done, each with why not (`why`, null when it can): 'preview', '4k' (it is
// that large already), 'over' (it would be larger than 4K), 'words' (no saved prompt), 'step' (a side is no multiple of 64), 'mac',
// 'size' (not one second of this size here), 'seconds' (longer than the `most` seconds this computer makes at once) or 'checking'
// (not answered yet). `mac`: the detailed step is not made on a Mac.
export function upscaleWays(row, offer, mac = false) {
    const g = row?.geometry || {}, preview = Boolean(row?.preview), size = upscaleSize(g.width, g.height);
    const frames = offer?.frames(row), most = Number.isSafeInteger(frames) ? Math.floor(frames / 12) / 2 : 0;
    const detailed = mac ? 'mac' : row?.saved_request === false ? 'words' : !size ? 'step' : !Number.isSafeInteger(frames) ? 'checking'
        : framesOn24(g) <= frames ? null : most > 0 ? 'seconds' : 'size';
    const fast = fastSize(g.width, g.height), large = upscale4kSize(g.width, g.height);
    return [['upscale-fast', 'fast', fast, 'fast', fast ? null : 'over'], ['upscale', 'detailed', size, '', detailed], ['upscale-4k', '4k', large, '4k', large ? null : '4k']]
        .map(([id, kind, larger, to, why]) => ({id, kind, to, why: preview ? 'preview' : why, width: larger?.width ?? 0, height: larger?.height ?? 0,
            ...(why === 'seconds' ? {most, seconds: Math.round(framesOn24(g) / 2.4) / 10} : {}), note: why || preview ? null : noteOf(row, offer, kind)}));
}
export const UPSCALE_QUEUED = ['Queued. It appears in "Creations" when done.', '已加入队列，完成后在“作品”里。'];
export const UPSCALE_FAILED = ['Could not start upscaling: ', '未能开始放大：'];
export function upscaleChoices(row, offer) {
    const rows = [['upscale-fast', 'fast', upscaleFastOffer(row), {to: 'fast'}], ['upscale', 'detailed', offer?.offer(row), {}],
        ['upscale-4k', '4k', upscale4kOffer(row), {to: '4k'}]].filter(([, , larger]) => larger);
    const detailed = rows.some(([, kind]) => kind === 'detailed');
    return rows.map(([id, kind, larger, options]) => {
        const size = `${larger.width} × ${larger.height}`;
        const label = kind === 'detailed' ? ['Upscale to {size} (detailed)', '放大到 {size}（精细）', { size }] : ['Upscale to {size}', '放大到 {size}', { size }];
        const use = ROW_USE[kind === '4k' && !detailed ? '4k-alone' : kind];
        return {id, kind, width: larger.width, height: larger.height, options, label, use, note: noteOf(row, offer, kind)};
    });
}

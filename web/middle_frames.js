// Middle frames: still pictures a video passes through between its first and last frame, each at a time in seconds.
// The engine puts each at a frame number (round(seconds * 24)) strictly between the first frame (0) and the last (frames - 1).
const FPS = 24;
// The generated length is aligned up to 17 n + 5 frames (freevideo_engine/geometry.py).
export const alignedFrames = seconds => {
    const requested = Math.ceil(seconds * FPS);
    return requested + (((5 - requested) % 17) + 17) % 17;
};
// One decimal for typing, two for the legal range: 0.04 and 4.92, without a trailing zero.
export const shown = value => String(Math.round(value * 100) / 100);
export const frameOf = at => Math.round(at * FPS);
// The time stored on a row; a missing or unreadable one is NaN, never 0.
export const secondsOf = row => row?.seconds === null || row?.seconds === undefined || row?.seconds === '' ? NaN : Number(row.seconds);
// null when the length is not known (the panel is not connected to a video yet): nothing can be said about the range.
export const SINGLE_SECONDS = 30; // from this length a video is made in parts, and the middle frames belong to the first part only
// `seconds` may be {seconds, whole: true} here and below: a video made in parts, or one that goes on from another, whose frames each go to
// the part that shows their time. It shows just the length asked for, however long.
export function timeRange(seconds) {
    if (seconds?.whole) {
        const frames = Math.ceil(seconds.seconds * FPS - 1e-6);
        return frames > 2 ? {min: 1 / FPS, max: (frames - 2) / FPS, last: (frames - 1) / FPS} : null;
    }
    if (!(seconds > 0) || seconds >= SINGLE_SECONDS) return null;
    return {min: 1 / FPS, max: (alignedFrames(seconds) - 2) / FPS, last: (alignedFrames(seconds) - 1) / FPS};
}
// The middle of the longest stretch between the first frame, the last frame and the middle frames already set,
// to 0.1 s. The first picture goes to the centre, the next ones to 1/4 and 3/4.
export function defaultTime(existing, seconds) {
    const range = timeRange(seconds);
    if (!range) return 2.5;
    const stops = [0, ...existing.filter(Number.isFinite).sort((a, b) => a - b), range.last];
    let best = [stops[0], stops[1]];
    for (let i = 1; i + 1 < stops.length; i++) if (stops[i + 1] - stops[i] > best[1] - best[0] + 1e-9) best = [stops[i], stops[i + 1]];
    const middle = Math.round((best[0] + best[1]) / 2 * 10) / 10;
    return Math.min(Math.max(middle, Math.ceil(range.min * 10) / 10), Math.floor(range.max * 10) / 10);
}
// One finding per picture: 'range' (outside the video) or 'same' (the same frame as an earlier picture).
export function timeProblems(times, seconds) {
    const range = timeRange(seconds), seen = new Map(), found = [];
    times.forEach((at, index) => {
        if (!Number.isFinite(at)) { found.push({index, code: 'range'}); return; }
        const frame = frameOf(at);
        if (frame < 1 || (range && frame > Math.round(range.max * FPS))) found.push({index, code: 'range'});
        else if (seen.has(frame)) found.push({index, code: 'same'});
        else seen.set(frame, index);
    });
    return found;
}
export function problemText(problem, seconds, t) {
    if (problem.code === 'same') return t('Same time as another middle frame. Choose a different time.', '和另一张中间帧的时间相同，请错开。');
    const range = timeRange(seconds);
    return range ? t('Must be between {min} and {max} s.', '时间需在 {min} 到 {max} 秒之间。', { min: shown(range.min), max: shown(range.max) })
        : t('Enter a time in seconds.', '请填写时间（秒）。');
}
export const labels = {
    role: t => t('Middle frame', '中间帧'),
    time: t => t('At', '时间'),
    unit: t => t('s', '秒'),
    needsBoth: t => t('Middle frames need both a first and a last frame.', '中间帧需要同时有首帧和尾帧。'),
    firstPartOnly: t => t('Middle frames apply to the first part only.', '中间帧只用于第一段。'),
    continuing: t => t('When extending a video, middle frames are not used; the first and last frames are used as references.',
        '接着生成时不使用中间帧，首尾帧会用作参考图。'),
    mode: (count, t) => count === 1 ? t('First + last frame · 1 middle frame', '首尾帧生成 · 1 张中间帧')
        : t('First + last frame · {count} middle frames', '首尾帧生成 · {count} 张中间帧', { count }),
    chipTitle: (at, t) => `${t('Middle frame', '中间帧')} · ${shown(at)} ${t('s', '秒')}`,
};
// The sentence for the notice line when the middle frames cannot be used as they are; '' when they can.
// `rows` are the enabled media rows of the panel, `linked` the number of first/last/reference sockets connected.
// A line that is not a fault: a long video is made in parts and only its first part takes the middle frames.
// The same for whatever length is made in parts: neither the middle frames nor the last one go to the later parts
// (comfy_chain.py ComfyHost.continued), so the last frame ends the first part.
export function firstPartInfo(rows, t) {
    const last = rows.some(row => row.role === 'last'), middle = rows.some(row => row.role === 'middle');
    return last && middle ? t('The middle and last frames apply to the first part only.', '中间帧和尾帧只用于第一段。')
        : last ? t('The last frame applies to the first part only, not the end of the video.', '尾帧只用于第一段，不在整条视频的末尾。')
        : middle ? labels.firstPartOnly(t) : '';
}
export const middleInfo = (rows, seconds, t) => seconds >= SINGLE_SECONDS && rows.some(row => row.role === 'middle') ? labels.firstPartOnly(t) : '';
// Only the Mac engine needs a first and a last frame around them.
export function middleNotice(rows, {first, last, references, seconds, mac = false}, t) {
    const middle = rows.filter(row => row.role === 'middle');
    if (!middle.length) return '';
    if (mac && (!first || !last)) return labels.needsBoth(t);
    const problem = timeProblems(middle.map(secondsOf), seconds)[0];
    return problem ? problemText(problem, seconds, t) : '';
}

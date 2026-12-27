import {chainPosition} from './studio_chain.js';
// Data shaping only. Backend identifiers are never guessed from the current job.
// The phone page's own t: English and Chinese, with {name} placeholders filled (web/i18n.js is not among the files the
// phone page is served).
const fillText = (text, values) => values ? String(text).replace(/\{(\w+)\}/g, (whole, name) => Object.prototype.hasOwnProperty.call(values, name) ? String(values[name]) : whole) : text;
export const phoneText = (language = '') => String(language).toLowerCase().startsWith('zh') ? (en, zh, values) => fillText(zh, values) : (en, zh, values) => fillText(en, values);
export const activeJob = job => ['running', 'cancelling'].includes(job.status);
export const queuedJob = job => ['waiting', 'queued'].includes(job.status);
// A job's time as FreeVideo sends it (2026-12-24T10:58:03Z), or in seconds; 0 when it has none.
export const jobTime = value => (typeof value === 'number' ? value * 1000 : Date.parse(value)) || 0;
export function jobGroups(jobs) {
    const rows = Object.values(jobs).filter(job => ['generate', 'assemble'].includes(job.kind));
    return {running: rows.filter(activeJob), queued: rows.filter(queuedJob).sort((a, b) => (a.progress?.queue_position ?? Infinity) - (b.progress?.queue_position ?? Infinity) || jobTime(a.created_at) - jobTime(b.created_at)),
        done: rows.filter(job => job.status === 'succeeded').sort((a, b) => jobTime(b.finished_at) - jobTime(a.finished_at) || jobTime(b.created_at) - jobTime(a.created_at))};
}
export function mergePhoneJobs(previous, chat, activity, snapshots = []) {
    const jobs = {...previous};
    for (const row of [...Object.values(chat), ...activity]) {
        const old = jobs[row.id] || {};
        jobs[row.id] = {...old, ...row, progress: {...old.progress, ...row.progress}};
    }
    for (const job of Object.values(jobs)) {
        if (!activeJob(job)) continue;
        const message = snapshots.find(m => m.job_id === job.id || (job.node != null && job.prompt_id && String(m.node) === String(job.node) && m.prompt_id === job.prompt_id));
        if (message) job.progress = {...job.progress, ...message,
            fraction: message.overall?.fraction ?? job.progress?.fraction,
            remaining_seconds: message.overall?.remaining_seconds ?? job.progress?.remaining_seconds};
    }
    return jobs;
}
export function retryWords(seconds, t) {
    const count = Math.ceil(Math.max(0, seconds));
    return count > 90 ? t('Too many attempts. Try again in {minutes} min.', '尝试次数过多，请 {minutes} 分钟后再试。', { minutes: Math.ceil(count / 60) })
        : t('Too many attempts. Try again in {count} s.', '尝试次数过多，请 {count} 秒后再试。', { count });
}
export function queueWords(index, t) {
    const n = index + 1, mod = n % 100;
    const suffix = mod >= 11 && mod <= 13 ? 'th' : ({1: 'st', 2: 'nd', 3: 'rd'}[n % 10] || 'th');
    return t(index === 0 ? 'Next' : `${n}${suffix}`, `第 ${n} 个`);
}
export function remainingWords(seconds, t) {
    if (!(seconds > 0)) return '';
    return seconds >= 60 ? t('About {minutes} min left', '还要约 {minutes} 分钟', { minutes: Math.ceil(seconds / 60) }) : t('Under 1 min', '不到 1 分钟');
}
export function mediaPath(value, kind = 'video') {
    if (typeof value !== 'string' || !value.startsWith('/') || value.startsWith('//')) return '';
    const path = value.split('?')[0];
    return (kind === 'video' ? path === '/freevideo/agent/chat/video' : ['/view', '/freevideo/library/thumbnail'].includes(path) || /^\/freevideo\/frame-preview\/[^/]+$/.test(path)) ? value : '';
}
export const isIOS = navigator => /iPad|iPhone|iPod/.test(navigator.userAgent || '') || navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1;
export async function saveVideo(job, {navigator: nav = globalThis.navigator, fetch: get = globalThis.fetch, download, File: FileType = globalThis.File} = {}) {
    const playing = mediaPath(job.play); if (!playing) throw new Error('Video unavailable');
    const path = playing + (playing.includes('?') ? '&' : '?') + 'save=1';  // the copy without the prompt, as every download
    if (isIOS(nav) && nav.share && FileType) {
        const response = await get(path, {credentials: 'same-origin'});
        if (!response.ok) throw Object.assign(new Error('Video unavailable'), {status: response.status});
        const file = new FileType([await response.blob()], 'FreeVideo.mp4', {type: 'video/mp4'});
        if (!nav.canShare || nav.canShare({files: [file]})) {
            try { await nav.share({files: [file]}); return 'shared'; }
            catch (error) {
                if (error.name === 'AbortError') return 'cancelled';
                // Fetched for longer than a press counts: the browser opens no share sheet then, and the file is downloaded.
                if (error.name !== 'NotAllowedError') throw error;
            }
        }
    }
    download(path, 'FreeVideo.mp4'); return 'downloaded';
}

export function applyPhoneChain(job, chain) {
    if (!chain) return job;
    const position = chainPosition(chain), overall = chain.overall || {};
    return {...job, status: chain.state === 'queued' || chain.waiting === true ? 'waiting' : job.status,
        progress: {...job.progress, ...(Number.isFinite(overall.fraction) ? {fraction: overall.fraction} : {}),
            ...(Number.isFinite(overall.remaining_seconds) ? {remaining_seconds: overall.remaining_seconds} : {}),
            block: {index: position.index + 1, total: position.count}, waiting: chain.waiting === true}};
}
export function phonePartWords(job, t) {
    const b = job.progress?.block;
    if (!(b?.total > 1)) return '';
    return job.progress.waiting ? t('Waiting in queue · Part {index} of {total}', '正在排队 · 第 {index} 段，共 {total} 段', { index: b.index, total: b.total })
        : t('Part {index} of {total}', '第 {index} 段，共 {total} 段', { index: b.index, total: b.total });
}

// Ignore heartbeat-only fields when deciding whether a card needs repainting.
export function phoneJobKey(job = {}) {
    const p = job.progress || {};
    return [job.id, job.kind, job.status, job.label, job.play, job.thumbnail, job.width, job.height, job.node,
        job.seconds, job.finished_at, p.fraction, p.remaining_seconds, p.queue_position, p.block, p.waiting,
        p.frame_preview?.serial, p.frame_preview?.frames];
}

export function longGeneration(value) {
    if (!value || ['succeeded', 'failed', 'cancelled', 'complete'].includes(value.status || value.phase)) return false;
    if (value.status && value.status !== 'running' || ['queued', 'waiting'].includes(value.phase)) return false;
    const p = value.progress || value;
    return Number(p.remaining_seconds ?? p.overall?.remaining_seconds) > 120 || Number(p.elapsed_seconds ?? p.overall?.elapsed_seconds) >= 120;
}

// Why a request from the phone failed, in one sentence: the computer could not be reached (no reply at all), or
// FreeVideo on it ran into an error (its own sentence when it wrote one). The report carries the status (failureReport).
// `what` is the action as [English, Chinese], e.g. ['send', '发送'].
// No assistant is connected on the computer (the engine's 409 not_connected): the phone's conversation needs one.
export const notConnected = error => error?.data?.error?.code === 'not_connected';
// The person at the computer has not allowed other devices to use the assistant (freevideo_engine/lan_assistant.py): 'ask'
// while they are asked there, 'closed' while no page is open there to ask on, 'refuse' once they said no; '' for any other failure.
export const notAllowed = error => error?.data?.error?.code !== 'device_not_allowed' ? ''
    : ['closed', 'refuse'].includes(error.data.error.details?.[0]?.reason) ? error.data.error.details[0].reason : 'ask';
// `sent`: the message in the box goes by itself once it is allowed (an answer to a question does not).
export const allowWords = (state, t, sent = true) => state === 'refuse' ? t('Other devices cannot use the AI assistant. It can be allowed under "Phone access" on the computer that runs FreeVideo.', '其他设备不能使用 AI 助手。可以在运行 FreeVideo 的电脑上，从“手机连接”里允许。')
    : state === 'closed' ? t('Open FreeVideo on the computer that runs it, then choose "Allow".', '请在运行 FreeVideo 的电脑上打开 FreeVideo，再点“允许”。')
    : sent ? t('Choose "Allow" on the computer that runs FreeVideo. This message is then sent by itself.', '请在运行 FreeVideo 的电脑上点“允许”，这句话会自动发送。')
    : t('Choose "Allow" on the computer that runs FreeVideo.', '请在运行 FreeVideo 的电脑上点“允许”。');
const RAW_REPLY = /^(?:HTTP\s*)?\d{3}\b|^[a-z][a-z0-9]*(?:[_.:-][a-z0-9]+)+$|Error\b|Traceback|Unexpected token|JSON/;
export function phoneFailure(error, t, what) {
    if (notAllowed(error)) return allowWords(notAllowed(error), t, false);
    const action = t(...what);
    const status = Number(error?.status);
    if (!(Number.isInteger(status) && status >= 100 && status < 600)) {
        if (error?.name === 'TypeError' || error?.unreachable)
            return t('Could not {action}: the phone cannot reach FreeVideo on the computer. Check that the computer is on and connected to the same Wi-Fi.',
                '未能{action}：手机无法连接电脑上的 FreeVideo。请确认电脑已开机，并与手机连接同一个 Wi-Fi。', { action });
        return t('Could not {action}. Try again.', '未能{action}，请重试。', { action });
    }
    // Said in the page's language with what to do; the engine's own sentence is English only.
    if (notConnected(error))
        return t('The AI assistant on the computer is not connected. Once it is connected in Autopilot on the computer, this continues by itself.',
            '电脑上的 AI 助手尚未连接。在电脑的“AI 全自动”里连接后，会自动继续。');
    const said = error?.data?.error?.message ?? error?.data?.message ?? (typeof error?.data?.error === 'string' ? error.data.error : '');
    if (typeof said === 'string' && said.trim() && !RAW_REPLY.test(said.trim())) return said.trim();
    return t('Could not {action}: FreeVideo on the computer ran into an error. Try again; if it happens again, report the problem on the computer.',
        '未能{action}：电脑上的 FreeVideo 出错了。请重试；仍然出现时，请在电脑上提交问题。', { action });
}
// What the report of a failed request says: the sentence, and the HTTP status when the computer answered.
export const failureReport = (error, said) => (Number.isInteger(error?.status) && error.status ? `${said} (HTTP ${error.status})` : said);

// Why the ComfyUI before this one stopped, as far as the launcher saw it end. The page keeps the record it
// found when it loaded, so only an exit that happened afterwards is announced; a feedback message carries
// the newest record it knows. Only numbers and fixed words arrive from the engine, never log text.
import { translatorFor } from './i18n.js';
let baselineAt, latest = null, watching = null, latestAfterLoad = false, stopAnnounced = false;
// An end the page needs no notice for: a normal exit, or the launcher stopping the engine itself (a restart it was asked for).
const quiet = record => ['clean', 'stopped_by_us', 'interrupted'].includes(record?.exit_class);

const clock = at => {
    const time = new Date(at * 1000);
    return `${String(time.getHours()).padStart(2, '0')}:${String(time.getMinutes()).padStart(2, '0')}`;
};

async function load(api) {
    try {
        const response = await api.fetchApi('/freevideo/launcher/last-exit');
        if (!response.ok) return undefined;
        const value = (await response.json())?.exit;
        return value === null ? null : (value && Number.isFinite(value.at) ? value : undefined);
    } catch { return undefined; }
}

/** Whether the launcher said it was stopping FreeVideo because the user asked, and FreeVideo has not been back since. */
export const stoppedFromLauncher = () => stopAnnounced;
export function stoppedFromLauncherText(t = translatorFor(null, false)) {
    return t('FreeVideo was stopped from the launcher. Start it again from the launcher to continue.',
        'FreeVideo 已在启动器中停止。请在启动器中重新启动后继续。');
}
// The launcher is updating or switching versions, so the engine is away on purpose: 'update', 'back' or 'forward', else ''.
let awayFor = '';
export const setAwayFor = kind => { awayFor = kind || ''; };
export const awayForKind = () => awayFor;
/** The notice for an engine that is away on purpose, in the capsule's words, or '' when it is not. */
export function awayText(t = translatorFor(null, false), kind = awayFor) {
    return kind === 'back' ? t('Going back, back in a moment', '正在退回，完成后自动恢复')
        : kind === 'forward' ? t('Switching version, back in a moment', '正在切换版本，完成后自动恢复')
        : kind ? t('Updating, back in a moment', '正在更新，完成后自动恢复') : '';
}
const listening = new WeakSet();

/** Remember the record that exists now, once per page. */
export function watchEngineExit(api) {
    if (api.addEventListener && !listening.has(api)) {
        listening.add(api);
        api.addEventListener('freevideo_launcher_stopping', () => { stopAnnounced = true; });
        // Back again: a later end is not this stop.
        api.addEventListener('reconnected', () => { stopAnnounced = false; });
    }
    watching ??= load(api).then(value => { if (value !== undefined) { baselineAt = value?.at ?? 0; if (value) latest = value; } });
    return watching;
}

/** The record of an exit after this page loaded, or null. */
export async function newEngineExit(api) {
    await watchEngineExit(api);
    const value = await load(api);
    if (value === undefined) return null;
    // The first read failed, so this one is the page's baseline: nothing is announced for it.
    if (baselineAt === undefined) { baselineAt = value?.at ?? 0; if (value) latest = value; return null; }
    if (!value) return null;
    latest = value;
    if (value.at === baselineAt) return null;
    // Announced once: the next recovery says nothing unless the engine stops again.
    baselineAt = value.at;
    latestAfterLoad = true;
    return quiet(value) ? null : value;
}

/** The newest record this page has seen, for a feedback message; null when there is none. */
export function knownEngineExit() {
    return latest;
}

/** The record for a feedback message, with `seen`: a record read after this page loaded may be this page's stop, one that was
 * already there at load is an earlier one. Null when there is none. */
export function engineExitForReport() {
    return latest ? {...latest, seen: latestAfterLoad ? 'after_page_load' : 'at_page_load'} : null;
}

/** One sentence for the status line after the engine started again. The exit status stays in the report. */
export function engineExitText(record, t = translatorFor(null, false)) {
    return t('FreeVideo stopped unexpectedly at {time} and has been restarted.',
        'FreeVideo 于 {time} 意外停止，已重新启动。', { time: clock(record.at) });
}

// When the engine's loop was held up: times, lengths and the loop thread's innermost calls, as written by the engine
// (file names and functions only). A feedback message carries what the page has read; the page reads it once at load
// and again when a lost connection comes back, since a silent engine cannot be asked.
let stalls = [];

async function loadStalls(api) {
    try {
        const response = await api.fetchApi('/freevideo/launcher/loop-stalls', {cache: 'no-store'});
        if (!response.ok) return;
        const rows = (await response.json())?.stalls;
        stalls = Array.isArray(rows) ? rows.filter(row => row && Number.isFinite(row.at) && Number.isFinite(row.seconds))
            .slice(0, 2).map(row => ({at: row.at, seconds: row.seconds, recovered: row.recovered === true,
                loop: (Array.isArray(row.loop) ? row.loop : []).filter(call => typeof call === 'string').slice(-5).map(call => call.slice(0, 120))})) : [];
    } catch { /* The report only loses these facts. */ }
}

/** Read the engine's record of held-up moments; never throws. */
export function refreshLoopStalls(api) { return loadStalls(api); }

/** The newest records this page has read, for a feedback message; empty when there are none. */
export function knownLoopStalls() { return stalls; }

/** Why FreeVideo stopped, from the launcher's record of it: 'memory' (a Windows out-of-memory status, or SIGKILL while the
 * Linux kernel's out-of-memory count rose), 'ended' (the system or another program ended it), 'crashed', or 'unknown'
 * (an exit that cannot be told apart: the card says only that FreeVideo stopped unexpectedly). Null without a record. */
export function exitCause(record) {
    if (!record || typeof record !== 'object' || quiet(record)) return null;
    const kind = record.exit_class;
    if (kind === 'system_commit_limit' || kind === 'system_no_memory') return 'memory';
    if (kind === 'killed_by_signal' && record.code_text === 'SIGKILL' && record.oom_kills_since_start > 0) return 'memory';
    // SIGTERM while the count rose: systemd stopping the rest of a group after the kernel ended one of it for memory.
    // Only ComfyUI's own group's count (oom_scope cgroup): the computer's also counts other programs.
    if (kind === 'killed_by_signal' && record.code_text === 'SIGTERM' && record.oom_scope === 'cgroup' && record.oom_kills_since_start > 0) return 'memory_maybe';
    if (kind === 'killed_by_signal' || kind === 'terminated_externally') return 'ended';
    if (kind === 'native_crash' || kind === 'abort' || kind === 'system_stack_overflow') return 'crashed';
    return 'unknown';
}

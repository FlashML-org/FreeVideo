// A batch on the picture page: several pictures from one press of Generate, each with a seed of its own. This file holds the
// rules only and touches no page: the page gives it the way to send one picture, to wait for the end of one, and to cancel
// one (image_view.js), and shows the counts it reports.
//
// How a batch runs: every picture is sent to the engine at once, one request each, and waits in the engine's own line (the
// engine makes one at a time). Closing the page therefore does not stop the pictures already sent; they are made and kept.
// Each picture sends its own copy of the reference images, because the engine removes a picture's uploads when it ends.
// There is no limit on the number of pictures.
//
// What Stop and a failure do is a setting, not a fixed rule (BATCH_RULES): by default Stop ends the whole batch (the picture
// being made and every one waiting; what was made stays), a picture that fails does not end it, and only when the first two
// pictures fail for the same reason is the rest stopped (the reason would be the same for each).

export const BATCH_MIN = 2;
export const BATCH_DEFAULT = 4;

export const BATCH_RULES = Object.freeze({
    // 'all': Stop cancels the picture being made and every one after it. 'current': only the picture being made.
    stop: 'all',
    // The rest is stopped when this many pictures from the first one on have all failed for the same reason; 0 never stops it
    // (every picture is tried), 1 stops at the first failure.
    stopAfterSame: 2,
});

// The count the box holds: a whole number of at least BATCH_MIN; anything else (empty, text, a fraction) becomes the default or its whole part.
// A press just after Stop (a double click on the Generate key, Ctrl+Enter) must not start a new batch. The page keeps one guard and asks
// it at the entrance of its submit, before anything is added or written; a second is longer than a double click and the first delay of a
// held key, shorter than a deliberate restart. Held keys that repeat are ignored by the page itself (event.repeat).
export const STOP_GUARD_MS = 1000;
export function createStopGuard({now = Date.now, ms = STOP_GUARD_MS} = {}) {
    let at = -Infinity;
    return {
        mark() { at = now(); },
        clear() { at = -Infinity; },
        justStopped: () => now() - at < ms,
    };
}

export function clampCount(value, {min = BATCH_MIN, fallback = BATCH_DEFAULT} = {}) {
    const number = value == null || typeof value === 'string' && value.trim() === '' ? NaN : Number(value);
    if (!Number.isFinite(number)) return fallback;
    return Math.max(min, Math.floor(number));
}

// Seconds the batch is still expected to take: `each` seconds for every picture not yet made, the one in hand counted whole.
export function batchSeconds(each, total, made) {
    if (!(each > 0) || !(total > 0)) return 0;
    return Math.round(each * Math.max(0, total - Math.max(0, made)));
}

// The reason a picture failed, as one word to compare: the code the engine gave (a failed job's row, or a refused request's error).
export function reasonOf(picture) {
    return picture?.code || picture?.failure?.code || picture?.error?.code || 'generation_failed';
}

// Whether the rest of a batch is to be stopped: the first `n` pictures (by their place in the batch) have all ended, all failed, and all for the
// same reason. `pictures`: {index, status, code?}. Returns that reason, or '' when the rest goes on. Same rule as the engine's (service.py).
export function sameFailure(pictures, n = BATCH_RULES.stopAfterSame) {
    if (!(n > 0)) return '';
    const first = [...pictures].sort((a, b) => a.index - b.index).slice(0, n);
    if (first.length < n || first.some((p, at) => p.index !== at || !FAILED.has(p.status))) return '';
    const reasons = new Set(first.map(reasonOf));
    return reasons.size === 1 ? [...reasons][0] : '';
}

const FINAL = new Set(['done', 'failed', 'cancelled', 'interrupted']);
const FAILED = new Set(['failed', 'interrupted', 'gone', 'error']);

// Waits for the end of one job of the page's job store: {status, row} with the row as it ended; a row that vanishes without
// having been seen to end is {status: 'gone', row: null} (the record was removed).
export function waitForEnd(store, id) {
    return new Promise(resolve => {
        let seen = null, off = null, over = false;
        const end = result => { if (over) return; over = true; try { off?.(); } catch { /* nothing to undo */ } resolve(result); };
        const look = () => {
            const row = store.get(id);
            if (!row) { end({status: seen?.status === 'done' ? 'done' : 'gone', row: seen}); return; }
            seen = row;
            if (FINAL.has(row.status)) end({status: row.status, row});
        };
        off = store.subscribe(look, {id});
        if (over) { try { off?.(); } catch { /* ended while subscribing */ } }
    });
}

// A seed that no earlier picture of this batch used. `draw` gives a random one; a repeat is drawn again, then stepped past.
function freshSeed(draw, used) {
    let seed = draw();
    for (let tries = 0; used.has(seed) && tries < 8; tries++) seed = draw();
    while (used.has(seed)) seed += 1;
    return seed;
}

// start(index, seed) → {id}: sends picture `index` (from 0) with `seed`, with its own copy of the reference images; a refusal with a
//   code in `busy` is waited out and asked again; any other error is that picture's failure and is kept as it came.
// end(id) → {status, row}: resolves when that picture has ended (waitForEnd).
// cancel(id) → Promise: asks the engine to stop that picture (or take it out of the line).
// onChange(state) is told after every change. rules: see BATCH_RULES. guard: the page's stop guard, marked when Stop is pressed. firstSeed: the seed typed, for picture 1.
export function createBatch({
    count, start, end, cancel = async () => {}, onChange = () => {},
    draw = () => Math.floor(Math.random() * 2 ** 53), busy = ['busy', 'busy_video'], wait = 2000,
    sleep = ms => new Promise(done => setTimeout(done, ms)), rules = {}, guard = null, firstSeed = null,
} = {}) {
    const rule = {...BATCH_RULES, ...rules};
    const total = Math.max(1, Math.floor(count));
    const used = new Set(), pictures = [], watchers = [];   // pictures: one entry for each picture that was sent or that failed to be
    let phase = 'idle', ended = null, waiting = false, sending = null, running = null, halted = '';
    let stopAll = false, stopCurrent = false, left = false, onLeave = null, over = false;
    const leaving = new Promise(done => { onLeave = done; });

    const snapshot = () => {
        const sent = pictures.filter(p => p.id !== null);
        return {
            phase, total, ended, waiting, halted,
            made: pictures.filter(p => p.status === 'done').length,
            cancelled: pictures.filter(p => p.status === 'cancelled').length,
            failures: pictures.filter(p => FAILED.has(p.status)).map(p => ({index: p.index, id: p.id, code: reasonOf(p), failure: p.failure ?? null, error: p.error ?? null})),
            // Pictures sent and not ended: in the line or being made.
            open: sent.filter(p => !FINAL.has(p.status) && !FAILED.has(p.status)).length,
            // The picture being sent now (from 0), or -1; once all are sent, none is.
            sending: sending ? sending.index : -1,
            stopping: (stopAll || stopCurrent) && phase !== 'finished',
            // Never sent: what a batch ended early leaves, or what is still to go while it is sending.
            unsent: Math.max(0, total - pictures.length - (sending && !pictures.includes(sending) ? 1 : 0)),
            seeds: pictures.map(p => p.seed),
            pictures: pictures.map(p => ({...p})),
        };
    };
    const tell = () => { if (over) return; try { onChange(snapshot()); } catch (error) { console.warn('FreeVideo batch listener:', error); } };
    const giveUp = () => left || stopAll || stopCurrent || Boolean(halted);

    // Sends one picture, waiting out a full line. Its id, or null when it was given up on meanwhile; throws the picture's own error.
    async function send(index, seed) {
        for (;;) {
            if (giveUp()) return null;
            try { return (await start(index, seed))?.id ?? null; } catch (error) {
                if (!busy.includes(error?.code)) throw error;
                if (giveUp()) return null;
                waiting = true; tell();
                await Promise.race([sleep(wait), leaving]);
                waiting = false;
            }
        }
    }

    // Asks for every picture still open to stop; one the engine refuses to stop does not keep the others from being asked.
    async function cancelOpen(except = null) {
        const errors = [];
        await Promise.all(pictures.filter(p => p.id !== null && p !== except && !FINAL.has(p.status) && !FAILED.has(p.status)).map(async p => {
            try { await cancel(p.id); } catch (error) { errors.push(error); }
        }));
        if (errors.length) throw errors[0];
    }

    // The first pictures failed alike: no more are sent, and those still in the line are taken out.
    function checkSame() {
        if (halted || stopAll || left) return;
        const reason = sameFailure(pictures, rule.stopAfterSame);
        if (!reason) return;
        halted = reason; tell();
        cancelOpen().catch(() => { /* the engine stops them itself under the same rule */ });
    }

    function watch(entry) {
        watchers.push(end(entry.id).then(result => {
            if (over) return;
            entry.status = result.status; if (result.row?.failure) entry.failure = result.row.failure;
            // The engine took the waiting pictures out because the first two failed alike (it says so on each): a halt, not a Stop,
            // whichever answer the page sees first.
            const engineHalt = entry.status === 'cancelled' && result.row?.meta?.halted;
            if (engineHalt && !halted && !stopAll && !left) { halted = String(engineHalt); tell(); }   // the engine has cancelled the rest itself
            if (entry.status === 'cancelled' && !stopAll && !stopCurrent && !halted && rule.stop === 'all' && !entry.byBatch) {
                // Cancelled from outside (the job's own Stop, not this batch's) is a Stop of the whole batch under the 'all' rule.
                stopAll = true; cancelOpen().catch(() => {});
            }
            if (stopCurrent && sending === null) stopCurrent = false;
            checkSame(); tell();
        }));
    }

    async function run() {
        for (let index = 0; index < total && !giveUp(); index++) {
            const seed = index === 0 && Number.isSafeInteger(firstSeed) && firstSeed >= 0 ? firstSeed : freshSeed(draw, used); used.add(seed);
            const entry = {index, seed, id: null, status: 'sending'};
            sending = entry; stopCurrent = false; tell();
            let id = null;
            try { id = await send(index, seed); } catch (error) {
                entry.status = 'error'; entry.error = error; entry.code = error?.code || 'generation_failed'; pictures.push(entry); sending = null;
                checkSame(); tell(); continue;
            }
            if (id === null) {
                // Given up on before it was sent: nothing was made, and the seed is free again.
                used.delete(seed); sending = null;
                if (stopCurrent && !left && !stopAll && !halted) { pictures.push({...entry, status: 'cancelled'}); stopCurrent = false; tell(); continue; }
                break;
            }
            entry.id = id; entry.status = 'sent'; pictures.push(entry); sending = null; watch(entry); tell();
            // Stop pressed while the picture was on its way: it has an id now, so it can be told to stop.
            if (stopAll || stopCurrent || halted) { entry.byBatch = true; try { await cancel(id); } catch { /* it ends on its own */ } }
        }
        sending = null; phase = 'running'; tell();
        await Promise.race([Promise.all(watchers), leaving]);
        ended = left ? 'left' : halted ? 'halted' : stopAll ? 'stopped' : 'complete';
        phase = 'finished'; waiting = false; tell(); over = true;
        return snapshot();
    }

    return {
        // Sends the batch and resolves with its final state when every picture has ended. Once only.
        start() { if (!running) { phase = 'sending'; tell(); running = run(); } return running; },
        state: snapshot,
        // Stop pressed. Under the 'all' rule nothing more is sent and every picture in the line is cancelled with the one being made;
        // under 'current' only the one being made is. A cancel the engine refuses leaves the batch going, and the error comes back so
        // Stop can be pressed again.
        async stop() {
            if (phase === 'idle' || phase === 'finished' || stopAll) return;
            if (rule.stop === 'all') { stopAll = true; pictures.forEach(p => { if (p.id !== null) p.byBatch = true; }); } else { if (stopCurrent) return; stopCurrent = true; }
            guard?.mark(); tell();
            try {
                if (rule.stop === 'all') await cancelOpen();
                else { const now = pictures.find(p => p.status === 'sent' && p.id !== null); if (now) { now.byBatch = true; await cancel(now.id); } }
            } catch (error) { stopAll = stopCurrent = false; guard?.clear(); tell(); throw error; }
        },
        // The page is leaving: nothing more is sent; what was sent is left to be made.
        leave() { if (phase === 'finished' || left) return; left = true; onLeave(); },
    };
}

// ---- What the page says (the page gives `t`; the words are Lane's, design-lane5x.md sections 6, 7 and 10) ----

// "Image 3 of 200": the picture being made, counting from one.
export const imageOfWords = (index, total, t) => t('Image {i} of {n}', '第 {i}/{n} 张', {i: index + 1, n: total});

// What a batch says when it is over, in the status line: {text, failures, halted, haltedLine}. `failures`: each picture that failed, by its
// place (from one), for the "See why" list. Nothing is said while it goes on or when the page left it.
export function batchWords(state, t) {
    const none = {text: '', failures: [], halted: false, haltedLine: ''};
    if (!state || state.phase !== 'finished' || state.ended === 'left') return none;
    const total = state.total, made = state.made, failed = state.failures.length, halted = state.ended === 'halted';
    const failures = halted ? [] : state.failures.map(f => ({place: f.index + 1, index: f.index, id: f.id, code: f.code, failure: f.failure ?? null, error: f.error ?? null}));
    const cut = text => text.replace(/[.。]$/, '');
    const madeWords = t('Made {done} of {n} images.', '已生成 {done}/{n} 张。', {done: made, n: total});
    const failWords = t('{failed} could not be made.', '{failed} 张未能生成。', {failed});
    let parts;
    if (state.ended === 'complete' && !failed && made === total) parts = [t('Made all {n} images.', '已生成全部 {n} 张。', {n: total})];
    else if (state.ended === 'stopped' || halted) parts = [t('Stopped', '已停止'), failed && !halted ? cut(madeWords) : madeWords, ...(failed && !halted ? [failWords] : [])];
    else parts = [failed ? cut(madeWords) : madeWords, ...(failed ? [failWords] : [])];
    return {
        text: parts.join(t(' · ', ' · ')), failures, halted,
        haltedLine: halted ? t('The first two images failed for the same reason, so the rest of the batch was stopped.', '前两张因同一原因失败，剩下的图片已停止。') : '',
    };
}

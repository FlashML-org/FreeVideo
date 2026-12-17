// ComfyUI owns execution. This controller only submits frozen workflows and
// replenishes a loop after its previous request has actually completed.
import {fetchQueueRead, readEngineJson, detectBrowserExtension, isNetworkTypeError, wrappedFetchOnly, addConnectionFacts, connectionFacts} from './browser_extension.js';
import {clonePrompt} from './optional_inputs.js';
import {isStaleProgress} from './progress_connection.js';
const clone = clonePrompt;

// One dropped read is usually a connection reset or an engine restart. Only this many
// polls failing in a row are shown; the next successful read clears the notice.
// While the outage lasts the polls back off, and a loop is stopped once it passes the limit.
const OUTAGE_POLLS = 3, OUTAGE_LOOP_LIMIT_MS = 180000, OUTAGE_MAX_DELAY_MS = 8000;

// ComfyUI leaves a muted (2) or bypassed (4) node out of the request. The creation panel is where
// the node is used, so a request from it turns the node back on; true when it was off.
export function enableNode(node) {
    // Every request that wants the node on takes over from an earlier request's claim on its mode,
    // whether or not the node still needs switching.
    if (node) node.freevideoNodeOn = null;
    if (node?.mode !== 2 && node?.mode !== 4) return false;
    node.mode = 0;
    node.graph?.change?.(); node.setDirtyCanvas?.(true, true);
    return true;
}

// Like enableNode, for a request that may still fail: restore() puts the user's mode back, but only
// if nothing else has touched the node since (a hand edit, another request) and only once.
export function turnNodeOn(node) {
    const prior = node?.mode;
    if (!enableNode(node)) return null;
    const token = node.freevideoNodeOn = {};
    const release = () => { if (node.freevideoNodeOn === token) { node.freevideoNodeOn = null; return true; } return false; };
    return {
        done: release,
        restore() {
            if (!release() || node.mode !== 0) return;
            node.mode = prior;
            node.graph?.change?.(); node.setDirtyCanvas?.(true, true);
        },
    };
}

// Repeat the completed request, not an editor draft changed while it was running.
// Comfy's local history owns the prompt/media graph; no new server endpoint.
export async function regenerateResult(api, nodeId, result, currentPrompt) {
    nodeId = String(nodeId);
    const path = result.request_id ? '/history/' + encodeURIComponent(result.request_id) : '/history?max_items=64';
    let rows = [];
    try {
        const response = await fetchQueueRead(api, path);
        if (response.ok) rows = Object.values(await response.json());
    } catch (error) {
        if (detectBrowserExtension(error)) throw error;
        /* Cleared/unavailable history is an ordinary new generation. */
    }
    rows.sort((a, b) => (b.prompt?.[0] || 0) - (a.prompt?.[0] || 0));
    const saved = rows.find(row => row.outputs?.[nodeId]?.freevideo_summary?.[0]?.video === result.video
        && row.outputs[nodeId].freevideo_summary[0].result_cache_hit === true
        && row.status?.status_str === 'success' && row.status?.completed
        && row.prompt?.[2]?.[nodeId]?.class_type === 'FreeVideoGenerate');
    const snapshot = saved
        ? {output: clone(saved.prompt[2]), workflow: clone(saved.prompt[3]?.extra_pnginfo?.workflow || {})}
        : clone(await currentPrompt());
    snapshot.output[nodeId].inputs.force_regenerate = true;
    const reply = await api.queuePrompt(0, snapshot);
    if (!reply?.prompt_id) throw new Error('submit_failed');
    api.dispatchCustomEvent?.('promptQueued', {number: 0, batchCount: 1});
    return reply.prompt_id;
}
// Upscale a preview: queue the request that produced it with refine_from set.
// The bridge continues the preview's own saved request, so later editor
// changes cannot alter what is upscaled.
export async function upscaleResult(api, nodeId, result, currentPrompt) {
    nodeId = String(nodeId);
    if (!result?.preview || !result.video) throw new Error('not_preview');
    const path = result.request_id ? '/history/' + encodeURIComponent(result.request_id) : '/history?max_items=64';
    let rows = [];
    try {
        const response = await fetchQueueRead(api, path);
        if (response.ok) rows = Object.values(await response.json());
    } catch (error) {
        if (detectBrowserExtension(error)) throw error;
        /* Cleared/unavailable history: the bridge still uses the preview's request. */
    }
    rows.sort((a, b) => (b.prompt?.[0] || 0) - (a.prompt?.[0] || 0));
    const saved = rows.find(row => row.outputs?.[nodeId]?.freevideo_summary?.[0]?.video === result.video
        && row.status?.status_str === 'success' && row.status?.completed
        && row.prompt?.[2]?.[nodeId]?.class_type === 'FreeVideoGenerate');
    const snapshot = saved
        ? {output: clone(saved.prompt[2]), workflow: clone(saved.prompt[3]?.extra_pnginfo?.workflow || {})}
        : clone(await currentPrompt());
    if (!snapshot.output?.[nodeId]) throw new Error('missing_node');
    Object.assign(snapshot.output[nodeId].inputs, {preview: false, refine_from: result.video, force_regenerate: false});
    if ('fast_mode' in snapshot.output[nodeId].inputs) snapshot.output[nodeId].inputs.fast_mode = 'none';
    const reply = await api.queuePrompt(0, snapshot);
    if (!reply?.prompt_id) throw new Error('submit_failed');
    api.dispatchCustomEvent?.('promptQueued', {number: 0, batchCount: 1});
    return reply.prompt_id;
}

// Upscale a finished video by one step into a new creation. The bridge reads the source's own saved
// description and length; the node's current settings only carry the request through the queue.
// {to: '4k'} asks for the 4K size and {to: 'fast'} for the quick 1.5× size, both made frame by frame by a small model
// instead of the detailed 1.5× step (upscale_offer.upscaleChoices).
export async function upscaleWork(api, nodeId, result, currentPrompt, {to = ''} = {}) {
    nodeId = String(nodeId);
    if (!result?.video || result.preview) throw new Error('not_finished');
    if (!['', '4k', 'fast'].includes(to)) throw new Error('unknown_size');
    const snapshot = clone(await currentPrompt());
    if (!snapshot.output?.[nodeId]) throw new Error('missing_node');
    if ('fast_mode' in snapshot.output[nodeId].inputs) snapshot.output[nodeId].inputs.fast_mode = 'none';
    Object.assign(snapshot.output[nodeId].inputs, {preview: false, refine_from: '', upscale_from: result.video, upscale_to: to, force_regenerate: true});
    const reply = await api.queuePrompt(0, snapshot);
    if (!reply?.prompt_id) throw new Error('submit_failed');
    api.dispatchCustomEvent?.('promptQueued', {number: 0, batchCount: 1});
    return reply.prompt_id;
}

// Each preview owns its submission outcome; another preview waits its turn.
// Only duplicate clicks for the same pending preview share a promise.
export function createSecondPassQueue(api, nodeId, currentPrompt) {
    const pending = new Map();
    let tail = Promise.resolve();
    return result => {
        const key = result?.video;
        if (pending.has(key)) return pending.get(key);
        const request = tail.catch(() => {}).then(() => upscaleResult(api, typeof nodeId === 'function' ? nodeId() : nodeId, result, currentPrompt))
            .finally(() => { pending.delete(key); });
        pending.set(key, request); tail = request;
        return request;
    };
}

export function randomSeed() {
    const bytes = crypto.getRandomValues(new Uint32Array(2));
    return (bytes[0] & 0x1fffff) * 0x100000000 + bytes[1];
}

export function seededPrompt(snapshot, nodeId, seedIndex, seed) {
    const prompt = clone(snapshot);
    if (Number.isSafeInteger(seed)) {
        prompt.output[nodeId].inputs.seed = seed;
        const node = prompt.workflow?.nodes?.find(row => String(row.id) === String(nodeId));
        if (node && seedIndex >= 0 && Array.isArray(node.widgets_values)) node.widgets_values[seedIndex] = seed;
    }
    return prompt;
}

export function createStudioQueue(api, nodeId, {random = randomSeed, pollMs = 2000, onResult = () => {},
    formatError = error => error} = {}) {
    nodeId = String(nodeId);
    let running = null, pending = [], submitting = false, loop = null, timer = null, batch = null, adding = null;
    let runningAll = [], pooled = false;
    // Tasks in the queue that are not this node's (another window or node): the prompt model waits for them too.
    let others = 0;
    let refreshing = null, refreshAgain = false, lastError = null, disposed = false, outage = null, submitError = null;
    const listeners = new Set();
    const owned = new Set(), delivered = new Set();
    // Every request made here is remembered: a batch has no size of its own, and a cap would drop the first ones' results.
    function remember(id) { owned.add(id); }
    function result(id, output) {
        if (!owned.has(id) || delivered.has(id) || !output?.freevideo_summary?.[0]) return;
        delivered.add(id); onResult(output, id);
    }
    const state = () => ({running, pending, submitting, batch, looping: Boolean(loop?.active),
        loopCompleted: loop?.completed || 0, error: lastError, ...(others ? {others} : {}), ...(pooled ? {running_all: runningAll} : {})});
    const publish = () => { for (const listener of listeners) listener(state()); };
    function schedule() {
        clearTimeout(timer); timer = null;
        if (!disposed && pollMs && (listeners.size || loop?.active)) timer = setTimeout(() => refresh().catch(() => {}), outage && outage.failures > OUTAGE_POLLS
            ? Math.min(pollMs * 2 ** (outage.failures - OUTAGE_POLLS), OUTAGE_MAX_DELAY_MS) : pollMs);
    }
    function fail(error) {
        if (loop) loop.active = false;
        lastError = error; publish();
    }
    function matches(row) {
        return row[2]?.[nodeId]?.class_type === 'FreeVideoGenerate'
            && (!api.clientId || row[3]?.client_id === api.clientId);
    }
    const isObject = value => Boolean(value) && typeof value === 'object' && !Array.isArray(value);
    const entry = row => {
        // An older snapshot never moves a task's progress backwards.
        const snapshot = row[3]?.freevideo_progress?.[nodeId], known = runningAll.find(item => item.id === row[1])?.progress;
        const progress = snapshot && !isStaleProgress(known, snapshot) ? snapshot : known || snapshot;
        // A queued rewrite's request stays with the control process; the row says only where its rewrite is, and
        // (rewrite) that one is still to be made: the request leaves the inputs once it is rewritten.
        const inputs = clone(row[2][nodeId].inputs), rewrite = isObject(inputs.freevideo_enhance); delete inputs.freevideo_enhance;
        return {id: row[1], inputs, ...(rewrite ? {rewrite: true} : {}), ...(row[3]?.freevideo_enhance ? {enhance: clone(row[3].freevideo_enhance)} : {}),
            ...(row[3]?.freevideo_dispatch ? {executor: row[3].freevideo_dispatch, ...(progress ? {progress} : {})} : {})};
    };
    async function cancel(id) {
        const response = await api.fetchApi('/freevideo/cancel', {method: 'POST',
            headers: {'Content-Type': 'application/json'}, body: JSON.stringify({prompt_id: id, node_id: nodeId})});
        if (!response.ok) throw new Error('cancel_failed');
        return response.json();
    }
    // The page changes its list only after the server says where the request now is.
    async function moveFirst(id) {
        const response = await api.fetchApi('/freevideo/queue/first', {method: 'POST',
            headers: {'Content-Type': 'application/json'}, body: JSON.stringify({prompt_id: id, node_id: nodeId})});
        if (!response.ok) throw new Error('move_failed');
        const reply = await response.json();
        if (reply.status === 'unavailable') throw new Error('move_failed');
        await refresh();
        return reply;
    }
    async function submit(session, randomized) {
        let seed = session.snapshot.output[nodeId].inputs.seed;
        if (randomized) {
            const candidate = random();
            seed = candidate === session.lastSeed ? (candidate + 1) % Number.MAX_SAFE_INTEGER : candidate;
        }
        session.lastSeed = seed;
        const prompt = seededPrompt(session.snapshot, nodeId, session.seedIndex, seed);
        let reply;
        try {
            reply = await api.queuePrompt(0, prompt);
            if (!reply?.prompt_id) throw new Error('submit_failed');
        } catch (error) {
            // Format while the submitted snapshot is still available. The
            // editor may already contain different text by the time it fails.
            throw formatError(error, prompt);
        }
        remember(reply.prompt_id);
        session.onAccepted?.();
        if (session.repeat) {
            session.waiting = reply.prompt_id;
            // Stop may be clicked while the server is acknowledging submission.
            if (!session.active) {
                const response = await fetchQueueRead(api, '/queue');
                if (response.ok && (await readEngineJson(response)).queue_pending?.some(row => row[1] === reply.prompt_id)) await cancel(reply.prompt_id);
            }
        }
        api.dispatchCustomEvent?.('promptQueued', {number: 0, batchCount: 1});
        return reply.prompt_id;
    }
    async function advanceLoop() {
        const session = loop;
        if (!session?.active || session.sending || !session.waiting) return;
        if (runningAll.some(row => row.id === session.waiting) || pending.some(row => row.id === session.waiting)) return;
        const response = await fetchQueueRead(api, '/history/' + encodeURIComponent(session.waiting));
        if (!response.ok) throw new Error('queue_unavailable');
        const history = (await readEngineJson(response))[session.waiting];
        if (loop !== session || !session.active) return;
        result(session.waiting, history?.outputs?.[nodeId]);
        // A missing entry can mean a deleted queued request or cleared history.
        // Never guess success and start another expensive GPU job.
        if (!history?.status?.completed || history.status.status_str !== 'success') {
            session.active = false; lastError = new Error('loop_stopped'); return;
        }
        session.completed++; session.sending = true; publish();
        try { await submit(session, true); refreshAgain = true; }
        // The server may have accepted the request even though its reply was lost: submitting again could queue a second job.
        catch (error) { submitError = error; throw error; }
        finally { session.sending = false; }
    }
    async function readQueue() {
        const response = await fetchQueueRead(api, '/queue');
        if (!response.ok) throw new Error('queue_unavailable');
        const queue = await readEngineJson(response);
        runningAll = (queue.queue_running || []).filter(matches).map(entry);
        others = [...(queue.queue_running || []), ...(queue.queue_pending || [])].filter(row => !matches(row)).length;
        running = runningAll[0] || null;
        // Comfy returns its heap array; the queue number gives the real running order.
        pending = (queue.queue_pending || []).filter(matches).sort((a, b) => a[0] - b[0]).map(entry);
        pooled = [...runningAll, ...pending].some(row => row.executor) || runningAll.length > 1;
        for (const row of [...runningAll, ...pending]) remember(row.id);
        // A failing history read of a loop counts as part of the same outage: the count restarts only after the whole round worked.
        await advanceLoop();
        outage = null;
        if (isNetworkTypeError(lastError) && !lastError.loopStopped) lastError = null;
        publish();
    }
    function refresh() {
        if (disposed) return Promise.resolve();
        if (refreshing) { refreshAgain = true; return refreshing; }
        refreshing = (async () => {
            do { refreshAgain = false; await readQueue(); } while (refreshAgain && !disposed);
        })().catch(async error => {
            // Only a wrapped fetch is not proof of a blocking extension: it is counted as an outage like any other.
            const extension = detectBrowserExtension(error);
            if (!isNetworkTypeError(error) || error === submitError || (extension && !wrappedFetchOnly(extension))) { fail(error); throw error; }
            // A lost connection does not stop a loop at first: it only continues after a successful read.
            outage = {failures: (outage?.failures || 0) + 1, since: outage?.since ?? Date.now(), connection: outage?.connection};
            if (outage.failures < OUTAGE_POLLS) return;
            // The notice for a stopped loop stays as it is while the outage goes on.
            if (lastError?.loopStopped) throw error;
            // The first notice of an outage asks once whether the engine answers now; every report of the outage carries it.
            if (!outage.connection) outage.connection = await connectionFacts(api).catch(() => null);
            if (typeof error === 'object' && outage.connection && !error.connection) error.connection = outage.connection;
            const lasted = Date.now() - outage.since, giveUp = lasted >= OUTAGE_LOOP_LIMIT_MS && loop?.active;
            const note = `Queue reads failed ${outage.failures} times in a row over ${Math.round(lasted / 1000)} s; `
                + `online=${globalThis.navigator?.onLine}, page hidden=${globalThis.document?.hidden}.${giveUp ? ' The loop was stopped.' : ''}`;
            if (typeof error === 'object' && !String(error.details || '').includes('Queue reads failed')) error.details = [error.details, note].filter(Boolean).join('\n');
            // A stopped loop keeps its notice after the connection returns, so the user sees why it stopped.
            if (giveUp) { if (typeof error === 'object') error.loopStopped = true; fail(error); throw error; }
            lastError = error; publish(); throw error;
        }).finally(() => { refreshing = null; schedule(); });
        return refreshing;
    }
    async function start(snapshot, {count = 1, repeat = false, seedIndex = -1, onAccepted = null, texts = null, textIndex = -1, media = null, saved = null, seconds = null} = {}) {
        if (submitting) throw new Error('submitting');
        // One prompt per line: one request for each line, each with its own text.
        if (texts) {
            if (repeat || !Array.isArray(texts) || texts.some(text => typeof text !== 'string' || !text)) throw new Error('invalid_texts');
            count = texts.length;
            // `media`: the media list each line takes ({node, assets, saved, assetsIndex}, one per line; `saved` is the list
            // the saved workflow keeps, `assets` the one the request sends), or null to keep the
            // request's own list for every line. `saved`: each line as the box shows it, kept in the saved workflow (the
            // request's text may be expanded); null keeps the request's text.
            if (media && (!Array.isArray(media) || media.length !== texts.length)) throw new Error('invalid_media');
            if (seconds && (!Array.isArray(seconds) || seconds.length !== texts.length)) throw new Error('invalid_texts');
            if (saved && (!Array.isArray(saved) || saved.length !== texts.length)) throw new Error('invalid_texts');
        }
        // A batch has no number of its own: every line, or every count, is one request made as it is added.
        if (!Number.isInteger(count) || count < 1) throw new Error('invalid_count');
        if (repeat && loop?.active) throw new Error('loop_active');
        if (!snapshot.output?.[nodeId]) throw new Error('missing_node');
        if ((repeat || count > 1) && !Number.isSafeInteger(snapshot.output[nodeId].inputs.seed)) throw new Error('linked_seed');
        const session = {snapshot: clone(snapshot), seedIndex, repeat, active: repeat, completed: 0, waiting: null, sending: true, onAccepted};
        const savedLines = saved, ownSeconds = snapshot.output[nodeId].inputs.seconds;
        if (repeat) loop = session;
        adding = session; let added = 0;
        submitting = true; lastError = null; publish();
        try {
            // Several requests added one after another say how far they are; one request has no count to show.
            if (!repeat && count > 1) { batch = {done: 0, total: count}; publish(); }
            for (let i = 0; i < (repeat ? 1 : count) && !session.stopped; i++) {
                if (texts) {
                    session.snapshot.output[nodeId].inputs.text = texts[i];
                    if (seconds) {
                        session.snapshot.output[nodeId].inputs.seconds = typeof seconds[i] === 'number' ? seconds[i] : ownSeconds;
                    }
                    // The saved workflow keeps the line it was made from, so reopening the work shows that text.
                    const saved = session.snapshot.workflow?.nodes?.find(row => String(row.id) === nodeId), lines = savedLines;
                    if (saved && textIndex >= 0 && Array.isArray(saved.widgets_values)) saved.widgets_values[textIndex] = lines?.[i] ?? texts[i];
                    const own = media?.[i];
                    if (own && session.snapshot.output[own.node]) {
                        session.snapshot.output[own.node].inputs.assets = own.assets;
                        // Reopening the work shows the media that line took.
                        const list = session.snapshot.workflow?.nodes?.find(row => String(row.id) === String(own.node));
                        if (list && own.assetsIndex >= 0 && Array.isArray(list.widgets_values)) list.widgets_values[own.assetsIndex] = own.saved ?? own.assets;
                    }
                }
                await submit(session, repeat || count > 1);
                added = i + 1;
                if (batch) { batch = {done: i + 1, total: count}; publish(); }
            }
        } catch (error) {
            await addConnectionFacts(error, api);
            fail(error); throw error;
        }
        finally { session.sending = false; submitting = false; batch = null; adding = null; publish(); await refresh().catch(() => {}); }
        // Stopped part-way: what was added stays in the queue, and the page says how many.
        // (Stopped while the last one was in flight: nothing was left out, so there is nothing to say.)
        if (session.stopped && added < count) return {added, total: count};
    }
    // Stops the batch being added; the requests already added stay.
    // A second press just after stopping (a double click, Ctrl+Enter) would start a new batch at once; the page asks justStopped()
    // before it starts one. A second is longer than a double click and the first delay of a held key, shorter than a deliberate restart.
    const STOP_GUARD_MS = 1000;
    let stoppedAt = 0;
    function stopAdding() { if (adding) { adding.stopped = true; stoppedAt = Date.now(); } }
    const justStopped = () => stoppedAt > 0 && Date.now() - stoppedAt < STOP_GUARD_MS;
    async function stopLoop() {
        const session = loop;
        if (!session) return;
        session.active = false; publish();
        await refresh();
        if (pending.some(row => row.id === session.waiting)) await cancel(session.waiting);
        await refresh();
    }
    const onStatus = () => { if (listeners.size || loop?.active) refresh().catch(() => {}); };
    const onFailure = event => {
        if (event.detail?.prompt_id === loop?.waiting) { loop.active = false; lastError = new Error('loop_stopped'); publish(); }
        onStatus();
    };
    const onExecuted = event => {
        if (String(event.detail?.node) === nodeId) result(event.detail?.prompt_id, event.detail?.output);
    };
    const onProgress = event => {
        const message = event.detail;
        if (!message?.task_id || String(message.node) !== nodeId) return;
        const row = runningAll.find(row => row.id === message.task_id);
        if (row && !isStaleProgress(row.progress, message)) { row.progress = message; publish(); }
    };
    api.addEventListener('status', onStatus);
    api.addEventListener('execution_error', onFailure);
    api.addEventListener('execution_interrupted', onFailure);
    api.addEventListener('executed', onExecuted);
    api.addEventListener('freevideo_progress', onProgress);
    return {
        state, refresh, start, stopAdding, justStopped, stopLoop, moveFirst,
        subscribe(listener) { listeners.add(listener); listener(state()); schedule(); return () => { listeners.delete(listener); schedule(); }; },
        async cancel(id) {
            if (loop?.waiting === id) { loop.active = false; publish(); }
            const reply = await cancel(id); await refresh(); return reply;
        },
        dispose() {
            disposed = true; if (adding) adding.stopped = true; if (loop) loop.active = false; clearTimeout(timer); listeners.clear();
            api.removeEventListener('status', onStatus); api.removeEventListener('execution_error', onFailure);
            api.removeEventListener('execution_interrupted', onFailure);
            api.removeEventListener('executed', onExecuted);
            api.removeEventListener('freevideo_progress', onProgress);
        },
    };
}

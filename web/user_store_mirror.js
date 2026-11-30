// What the page keeps only in this browser (prompt histories and presets, picture prompts, tags and favorites, subtitle
// presets, export settings, the editor's unsent saves and each saved edit's typed words and queued parts, recent LoRAs,
// an unsent feedback text), also kept in the engine's user data
// (/freevideo/user-store, freevideo_engine/user_store.py). The browser's copy stays the one the page reads and
// writes: a change here is sent there, read back and checked; the engine's copy is written into the browser only for
// a key the browser does not have at all (a new address or port, or site data cleared). ComfyUI's unsaved workflow
// tabs are backed up only, never written back, and not at all while ComfyUI keeps no drafts. Nothing here shows on
// the page; an engine without the store, or one that cannot be reached, leaves the page as it is.

const KEYS = new Set(['freevideo.prompts.history', 'freevideo.prompts.presets', 'freevideo.imageView.prompts',
    'freevideo.imageView.presets', 'freevideo.imageView.meta', 'freevideo.library.tags', 'freevideo.library.picture-favorites',
    'freevideo.subtitle-presets', 'freevideo.editor.export-settings', 'freevideo_lora_recent', 'freevideo_image_loras',
    'freevideo.feedback-draft']);
const OUTBOX = /^fv-editor-outbox(?::[A-Za-z0-9_-]{1,64})?$/;
// A saved edit's view (editor.js viewPrefix): an unsaved edit's (draft:…) lives only in its tab.
const VIEW = /^fv-editor-view:e-[0-9a-f]{32}$/;
const DRAFT = /^Comfy\.Workflow\.Draft[^\x00-\x1f\x7f]{0,200}$/;
const BASE = '/freevideo/user-store';
const WAIT = 800;
// A workflow tab's draft is written on every change of the graph and may be megabytes: sent less often.
const DRAFT_WAIT = 5000;
// Keys removed in this browser whose removal the engine may not have heard yet (the page closed first). A key here is
// never written back; its removal is sent again. Not itself a listed key.
export const REMOVED = 'freevideo.user-store.removed';
const TRIES = 3;
// After an engine that cannot be reached: wait, doubling each time, up to a cap; a success starts over.
const PAUSE = 60_000, PAUSE_MAX = 30 * 60_000;

// Whether a key is kept in the engine too, and whether it may ever be written back into the browser.
export const kept = key => typeof key === 'string' && (KEYS.has(key) || OUTBOX.test(key) || VIEW.test(key) || DRAFT.test(key));
export const restorable = key => kept(key) && !DRAFT.test(key);
export const isDraft = key => typeof key === 'string' && DRAFT.test(key);

// SHA-256 of a string's UTF-8 bytes, as hex. A page on the LAN over plain http has no crypto.subtle.
const K = Uint32Array.from([0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786,
    0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
    0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb,
    0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f,
    0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2]);
export function sha256Plain(text) {
    const bytes = new TextEncoder().encode(String(text));
    const length = ((bytes.length + 9 + 63) >> 6) << 6, data = new Uint8Array(length);
    data.set(bytes); data[bytes.length] = 0x80;
    const view = new DataView(data.buffer), bits = bytes.length * 8;
    view.setUint32(length - 8, Math.floor(bits / 0x100000000)); view.setUint32(length - 4, bits >>> 0);
    const h = Uint32Array.from([0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19]);
    const w = new Uint32Array(64), rot = (x, n) => (x >>> n) | (x << (32 - n));
    for (let at = 0; at < length; at += 64) {
        for (let i = 0; i < 16; i++) w[i] = view.getUint32(at + i * 4);
        for (let i = 16; i < 64; i++) {
            const s0 = rot(w[i - 15], 7) ^ rot(w[i - 15], 18) ^ (w[i - 15] >>> 3), s1 = rot(w[i - 2], 17) ^ rot(w[i - 2], 19) ^ (w[i - 2] >>> 10);
            w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
        }
        let [a, b, c, d, e, f, g, k] = h;
        for (let i = 0; i < 64; i++) {
            const t1 = (k + (rot(e, 6) ^ rot(e, 11) ^ rot(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i]) >>> 0;
            const t2 = ((rot(a, 2) ^ rot(a, 13) ^ rot(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) >>> 0;
            k = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
        }
        [a, b, c, d, e, f, g, k].forEach((value, i) => { h[i] = (h[i] + value) >>> 0; });
    }
    return [...h].map(value => value.toString(16).padStart(8, '0')).join('');
}
export async function sha256(text) {
    const subtle = globalThis.crypto?.subtle;
    if (subtle?.digest) {
        try {
            const sum = await subtle.digest('SHA-256', new TextEncoder().encode(String(text)));
            return [...new Uint8Array(sum)].map(byte => byte.toString(16).padStart(2, '0')).join('');
        } catch { /* fall through */ }
    }
    return sha256Plain(text);
}

/**
 * The mirror of one browser storage. `request(method, path, body, headers)` -> {status, body} (a JSON body or null);
 * a thrown error is an unreachable engine. `persist()` says whether ComfyUI keeps workflow drafts (false: it does not).
 * `write(key, value)` writes into the browser without being sent back. Returns {changed(key), leave(), start(), flush()}.
 */
export function createMirror({storage, request, persist = () => undefined, write = null, wait = WAIT, timers = globalThis,
                              digest = sha256} = {}) {
    const revs = new Map(), pending = new Map(), queued = new Set();
    let csrf = null, stopped = 0, running = null, pauses = 0, later = null;
    const put = write || ((key, value) => storage.setItem(key, value));
    const path = key => BASE + '/' + encodeURIComponent(key);
    const read = key => { try { return storage.getItem(key); } catch { return null; } };
    const keys = () => { const found = []; try { for (let i = 0; i < storage.length; i++) found.push(storage.key(i)); } catch { /* none */ } return found.filter(kept); };
    const tombs = () => { try { const list = JSON.parse(read(REMOVED) || '[]'); return new Set(Array.isArray(list) ? list.filter(kept) : []); } catch { return new Set(); } };
    const keepTombs = list => { try { put(REMOVED, JSON.stringify([...list])); } catch { /* full: sent again from the timers */ } };
    const tomb = (key, on) => { const list = tombs(); if (list.has(key) === on) return; if (on) list.add(key); else list.delete(key); keepTombs(list); };
    const away = () => stopped && Date.now() < stopped;

    async function ask(method, url, body, headers) {
        try {
            return await request(method, url, body, headers);
        } catch (error) {
            pause();  // no answer at all (offline, the engine stopped): wait before asking again
            throw error;
        }
    }

    async function call(method, key, body) {
        csrf ||= globalThis.__freevideoProof?.() || null;  // handed over by the sign-in proxy (web/proxy_proof.js); none here
        const headers = csrf ? {'X-FreeVideo-CSRF': csrf} : {};
        let answer = await ask(method, key == null ? BASE : path(key), body, headers);
        if (answer.status === 403 && (answer.body?.error === 'forbidden' || answer.body?.error?.code === 'page_session_required')) {
            // Through the sign-in proxy a write carries this device's proof (asked for again when the one held is
            // refused: the proxy restarted); a page on this machine never needs it.
            const held = csrf;
            const proof = await ask('GET', '/m/csrf', null, {});
            csrf = typeof proof.body?.csrf === 'string' ? proof.body.csrf : null;
            if (csrf && csrf !== held) answer = await ask(method, key == null ? BASE : path(key), body, {'X-FreeVideo-CSRF': csrf});
        }
        if (answer.status >= 500 || answer.status === 405 || (answer.status === 404 && answer.body?.error == null)) {
            // An engine without the store, or one that cannot serve it now: try again later, less and less often.
            pause();
            throw new Error('unavailable');
        }
        pauses = 0;
        return answer;
    }

    // Send the browser's value of `key` (or its removal) and check what the engine kept.
    async function send(key) {
        const backup = isDraft(key);
        const value = backup && persist() === false ? null : read(key);
        for (let attempt = 0; attempt < TRIES; attempt++) {
            if (value == null) {
                if (revs.has(key) || backup || tombs().has(key)) await call('DELETE', key);
                revs.delete(key);
                tomb(key, false);
                return;
            }
            let answer = await call('PUT', key, {value, rev: revs.get(key) ?? 0});
            if (answer.status === 409) {
                // The browser's copy is the one kept: write it over whatever the engine holds now.
                revs.set(key, answer.body?.rev ?? 0);
                answer = await call('PUT', key, {value, rev: revs.get(key)});
            }
            if (answer.status !== 200) return;  // refused (too large, not listed): the browser keeps its copy as ever
            revs.set(key, answer.body.rev);
            // The engine leaves out of a history what only deleted works had; the page's own check drops it here too.
            if (answer.body.filtered > 0) return;
            const back = await call('GET', key);
            if (back.status === 200 && back.body?.value === value && (backup || back.body.sha256 === await digest(value))) {
                revs.set(key, back.body.rev);
                return;
            }
            if (back.status === 200) revs.set(key, back.body.rev);
        }
    }

    function pause() {
        const span = Math.min(PAUSE * 2 ** pauses, PAUSE_MAX);
        pauses = Math.min(pauses + 1, 16);
        stopped = Date.now() + span;
        timers.clearTimeout(later);
        later = timers.setTimeout(() => { later = null; stopped = 0; if (queued.size) run(); }, span);
        later?.unref?.();  // a waiting retry never keeps a process (a test) alive
    }

    async function drain() {
        while (queued.size && !away()) {
            const [key] = queued; queued.delete(key);
            try { await send(key); } catch { queued.add(key); return; }
        }
    }
    function run() {
        if (!running) running = drain().finally(() => { running = null; if (queued.size && !away()) run(); });
        return running;
    }

    return {
        // The page wrote or removed `key`: send it once the writes settle.
        changed(key) {
            if (!kept(key)) return;
            // A removal is noted at once, so a page closed before it is sent does not bring the key back.
            tomb(key, read(key) == null);
            timers.clearTimeout(pending.get(key));
            pending.set(key, timers.setTimeout(() => { pending.delete(key); queued.add(key); if (!away()) run(); }, isDraft(key) ? Math.max(wait, DRAFT_WAIT) : wait));
        },
        // The page is going: the removals not sent yet go now, with a request that outlives the page.
        leave() {
            for (const key of tombs()) {
                try { request('DELETE', path(key), null, csrf ? {'X-FreeVideo-CSRF': csrf} : {}, {keepalive: true}).catch(() => {}); } catch { /* sent at the next load */ }
            }
        },
        // At start: write into the browser what only the engine has (a key the browser lacks entirely), and send
        // what differs. Drafts are never written back; with drafts off their backups go.
        async start() {
            let list;
            try { list = (await call('GET', null)).body?.keys; } catch { return false; }
            if (!Array.isArray(list)) return false;
            const removed = tombs();
            for (const row of list) {
                if (!kept(row?.key)) continue;
                revs.set(row.key, row.rev);
                const local = read(row.key);
                if (local == null && removed.has(row.key)) {
                    queued.add(row.key);  // removed here before the engine heard it: send the removal, never write it back
                } else if (local == null && restorable(row.key)) {
                    let back;
                    try { back = await call('GET', row.key); } catch { return false; }
                    if (back.status === 200 && typeof back.body?.value === 'string' && read(row.key) == null
                        && await digest(back.body.value) === back.body.sha256) {
                        // A browser that cannot take it (its storage full) skips this key; the others still come back.
                        try { put(row.key, back.body.value); revs.set(row.key, back.body.rev); } catch { /* left as it was */ }
                    }
                } else if (isDraft(row.key) ? persist() === false : local == null || await digest(local) !== row.sha256) {
                    // A draft's backup outlives the browser's copy (it is never written back) and is sent when the tab
                    // changes, not hashed here; with drafts off it goes.
                    queued.add(row.key);
                }
            }
            const known = new Set(list.map(row => row?.key));
            // A removal the engine has no key for is done.
            for (const key of removed) if (!known.has(key) && read(key) == null) tomb(key, false);
            for (const key of keys()) if (!known.has(key)) queued.add(key);
            await run();
            return true;
        },
        // Everything waiting, now (tests; the page lets the timers do it).
        async flush() {
            for (const [key, timer] of pending) { timers.clearTimeout(timer); queued.add(key); }
            pending.clear();
            stopped = 0;
            await run();
        },
    };
}

let installed = null;

// The page's mirror: wraps this browser's storage writes once, so every module's writes are seen without changing
// them, and starts by comparing with the engine.
export function installMirror({storage = globalThis.localStorage, app = null} = {}) {
    if (installed || !storage) return installed;
    const proto = Object.getPrototypeOf(storage);
    const setItem = proto.setItem, removeItem = proto.removeItem;
    if (typeof setItem !== 'function' || typeof removeItem !== 'function') return null;
    const request = async (method, url, body, headers, {keepalive = false} = {}) => {
        const response = await fetch(url, {method, cache: 'no-store', credentials: 'same-origin', keepalive,
            headers: {...(body ? {'Content-Type': 'application/json'} : {}), ...headers}, ...(body ? {body: JSON.stringify(body)} : {})});
        let value = null;
        try { value = await response.json(); } catch { /* not JSON */ }
        return {status: response.status, body: value};
    };
    const persist = () => { try { const store = app?.extensionManager?.setting; return typeof store?.get === 'function' ? store.get('Comfy.Workflow.Persist') : app?.ui?.settings?.getSettingValue?.('Comfy.Workflow.Persist'); } catch { return undefined; } };
    const mirror = createMirror({storage, request, persist, write: (key, value) => setItem.call(storage, key, value)});
    // The browser's own write runs first and as it always did (its errors reach the caller unchanged); only a listed
    // key of this storage is then noted, and nothing the mirror does can fail the write.
    // The browser's own call gets the arguments as given (too few still throw as they did).
    proto.setItem = function (key) {
        const result = setItem.apply(this, arguments);
        if (this === storage && kept(key)) { try { mirror.changed(key); } catch { /* the write stands */ } }
        return result;
    };
    proto.removeItem = function (key) {
        const result = removeItem.apply(this, arguments);
        if (this === storage && kept(key)) { try { mirror.changed(key); } catch { /* the removal stands */ } }
        return result;
    };
    try { globalThis.addEventListener?.('pagehide', () => { try { mirror.leave(); } catch { /* the page goes as ever */ } }); } catch { /* none */ }
    installed = mirror;
    Promise.resolve().then(() => mirror.start()).catch(() => {});
    return mirror;
}

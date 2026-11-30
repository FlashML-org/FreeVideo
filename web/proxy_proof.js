// A page opened through the sign-in proxy proves each change it makes: the proxy hands the signed-in page its device's
// proof in the freevideo_proof cookie (readable by this page only), and a change sends it back as X-FreeVideo-CSRF, or,
// for a form post, as its fv_csrf field (never in an address). A page opened on this computer directly has no such cookie, and nothing
// is added to its requests.
const COOKIE = /(?:^|;\s*)freevideo_proof=([0-9a-f]{64})(?:;|$)/;
export const PROOF_HEADER = 'X-FreeVideo-CSRF';
export const PROOF_FIELD = 'fv_csrf';
const UNSAFE = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);
const unsafe = method => UNSAFE.has(String(method || 'GET').toUpperCase());

export function proof(doc = globalThis.document) {
    try { return COOKIE.exec(doc?.cookie || '')?.[1] || ''; } catch { return ''; }
}

// `headers` with the proof added for a change (a plain object; a Headers object or entries become one).
export function proofHeaders(method, headers = {}, doc) {
    const value = unsafe(method) ? proof(doc) : '';
    if (!value) return headers;
    const plain = typeof Headers === 'function' && headers instanceof Headers ? Object.fromEntries(headers.entries())
        : Array.isArray(headers) ? Object.fromEntries(headers) : {...headers};
    if (!Object.keys(plain).some(name => name.toLowerCase() === PROOF_HEADER.toLowerCase())) plain[PROOF_HEADER] = value;
    return plain;
}

// fetch options with the proof for a change.
export function withProof(init = {}, doc) {
    if (!unsafe(init?.method) || !proof(doc)) return init;
    return {...init, headers: proofHeaders(init.method, init.headers ?? {}, doc)};
}

// For XMLHttpRequest: call after open().
export function proveRequest(xhr, method, doc) {
    const value = unsafe(method) ? proof(doc) : '';
    if (value) xhr.setRequestHeader(PROOF_HEADER, value);
}

// The page's proof no longer holds even after the change was sent again (the page's session ended): said once, as a
// failure with the way back.
let expiredSaid = false;
export async function sayProofExpired() {
    if (expiredSaid) return;
    expiredSaid = true;
    try {
        const [{toast}, {isChinese, translator}] = await Promise.all([import('./notifications.js'), import('./i18n.js')]);
        const t = translator(isChinese());
        toast(t("This page's connection to FreeVideo has expired, so the change was not saved. Reload the page and repeat the action.",
                '这个页面与 FreeVideo 的连接已过期，改动没有保存。刷新页面后再操作一次。'),
            {tone: 'fail', action: {label: t('Reload page', '刷新页面'), run: () => globalThis.location?.reload()},
             keep: {sub: t('Reload the page and repeat the action', '刷新页面后再操作一次')}});
    } catch { /* not a page */ }
}

// Every change ComfyUI's page and FreeVideo send through api.fetchApi carries the proof (when there is one). The sign-in
// proxy's own first script (access_proxy.PAGE_PROOF_SCRIPT) also proves every fetch and XMLHttpRequest and sends a change
// refused for an old proof once more; this covers a page where that script did not run.
export function installProof(api) {
    if (!api || typeof api.fetchApi !== 'function' || api.fetchApi.freevideoProof) return;
    const original = api.fetchApi.bind(api);
    const proved = (route, options = {}) => original(route, unsafe(options?.method) ? withProof(options) : options);
    proved.freevideoProof = true;
    api.fetchApi = proved;
}

// Installed as soon as this file loads (ComfyUI loads every FreeVideo file): ComfyUI's api proves its changes, and the
// few FreeVideo requests sent around api.fetchApi (an upload with progress, the download form) ask __freevideoProof.
try {
    globalThis.__freevideoProof = () => proof();
    globalThis.__freevideoProofExpired = () => sayProofExpired();
    globalThis.addEventListener?.('freevideo-proof-expired', () => sayProofExpired());
    const comfy = globalThis.comfyAPI?.api?.api;
    if (comfy) installProof(comfy);
} catch { /* not a page */ }

// Evidence and copy shared by every FreeVideo error card. No notice is shown
// merely because an extension is installed or fetch has been wrapped.
// Store listings checked 2026-10-10. Firefox UUIDs and Safari identifiers are
// deliberately not mapped: they do not identify a store installation.
const chrome = (id, name) => ({id, name, source: `https://chromewebstore.google.com/detail/${id}`});
const edge = (id, name) => ({id, name, source: `https://microsoftedge.microsoft.com/addons/detail/${id}`});
export const KNOWN_EXTENSIONS = Object.freeze([
    chrome('ndcooeababalnlpkfedmmbbbgkljhpjf', ['ScriptCat', '脚本猫 ScriptCat']),
    edge('liilgpjgabokdklappibcjfablkpcekh', ['ScriptCat', '脚本猫 ScriptCat']),
    chrome('dhdgffkkebhmkfjojejmpbldmpobfkfo', ['Tampermonkey', 'Tampermonkey']),
    edge('iikmkjmpaadaobahmlepeloendndfphd', ['Tampermonkey', 'Tampermonkey']),
    chrome('gcalenpjmijncebpfijmoaglllgpjagf', ['Tampermonkey BETA', 'Tampermonkey BETA']),
    edge('fcmfnpggmnlmfebfghbfnillijihnkoh', ['Tampermonkey BETA', 'Tampermonkey BETA']),
    chrome('jinjaccalgkegednnccohejagnlnfdag', ['Violentmonkey', 'Violentmonkey']),
    edge('eeagobfjdenkkddmbclomhiblgggliao', ['Violentmonkey', 'Violentmonkey']),
    chrome('jfedfbgedapdagkghmgibemcoggfppbb', ['cat-catch', '猫抓']),
    edge('oohmdefbjalncfplafanlagojlakmjci', ['cat-catch', '猫抓']),
    chrome('cjpalhdlnbpafiamejdnhcphjbkeiagm', ['uBlock Origin', 'uBlock Origin']),
    edge('odfafepnkmbhccpbejgmiehpchacaeak', ['uBlock Origin', 'uBlock Origin']),
    chrome('ddkjiahejlhfcafbddmgiahcphecmpfh', ['uBlock Origin Lite', 'uBlock Origin Lite']),
    edge('cimighlppcgcoapaliogpjjdehbnofhn', ['uBlock Origin Lite', 'uBlock Origin Lite']),
    chrome('bgnkhhnnamicmpeenaelnjfhikgbkllg', ['AdGuard', 'AdGuard']),
    edge('pdffkfellgipmhklpdmokmckkkfcopbh', ['AdGuard', 'AdGuard']),
    chrome('gighmmpiobklfepjocnamgkkbiglidom', ['AdBlock', 'AdBlock']),
    edge('ndcileolkflehcjpmjnfbnaibdcgglog', ['AdBlock', 'AdBlock']),
    chrome('cfhdojbkjhnklbpkdaibdccddilifddb', ['Adblock Plus', 'Adblock Plus']),
    edge('gmgoamodcdcjnbaobigkjelfplakmdhh', ['Adblock Plus', 'Adblock Plus']),
]);
const byId = new Map(KNOWN_EXTENSIONS.map(row => [row.id, row]));
const marker = /(?:chrome|moz|safari-web)-extension:\/\/|\.user\.js\b|ERR_BLOCKED_BY_CLIENT/i;
const string = value => typeof value === 'string' ? value : '';
export function extensionErrorText(error, seen = new WeakSet()) {
    if (typeof error === 'string') return error;
    if (!error || typeof error !== 'object') return '';
    if (seen.has(error)) return '';
    seen.add(error);
    // Do not search workflow/input objects or arbitrary user text for evidence.
    return [error.name, error.message, error.stack, error.details, error.error_details,
        error.exception_type, error.exception_message,
        ...(Array.isArray(error.traceback) ? error.traceback : [error.traceback]),
        extensionErrorText(error.error, seen), extensionErrorText(error.response, seen), extensionErrorText(error.cause, seen)]
        .map(string).filter(Boolean).join('\n');
}
export function isNetworkTypeError(error) {
    const type = error?.name || error?.exception_type;
    const text = typeof error === 'string' ? error : string(error?.message) || string(error?.exception_message);
    return (type === 'TypeError' || /^TypeError:\s*/i.test(text))
        && /Failed to fetch|fetch failed|NetworkError(?: when attempting to fetch resource)?|network request failed|Load failed/i.test(text);
}
// A request the page gave up waiting for: the browser (or ComfyUI's own fetch) aborts it with a TimeoutError,
// e.g. "Fetch timeout" when POST /prompt is not answered in time. The engine may still have taken the request.
export function isRequestTimeout(error) {
    const type = error?.name || error?.exception_type;
    const text = typeof error === 'string' ? error : string(error?.message) || string(error?.exception_message);
    return type === 'TimeoutError' || /^TimeoutError:\s*/i.test(text);
}
// `stage` is the report's: 'queue' is a cancel, a reorder, a resume or redo from the list of parts, or a read of the queue.
export function requestTimeoutText(t, stage) {
    return stage === 'queue' ? t('The queue may have changed.', '队列状态可能已变化。')
        : t('The task may already have been accepted.', '任务可能已被接收。');
}
// What to do next: the engine may already hold a submitted task, so resubmitting blindly would queue it twice. In the
// queue stage nothing says "submit again": a task that is gone from the queue can be the cancel that worked.
export function requestTimeoutAction(t, stage) {
    return stage === 'queue' ? t('Check the queue\'s current state in a moment, then decide whether to act again.', '请稍后查看队列中的实际状态，再决定是否需要重新操作。')
        : t('Check the queue, and submit again only if the task is not there.', '请先查看队列，任务不在队列中时再重新提交。');
}
// One sentence for a dropped connection (engine closed, network lost); the raw
// browser wording stays in the technical details.
export function connectionLostText(t) { return t('Lost the connection to FreeVideo. Try again once it is back.', '与 FreeVideo 的连接已断开，恢复后请重试。'); }
// The read right after a lost connection was refused at once, on the computer the page runs on: nothing is
// listening there, so FreeVideo is not running. A read that timed out, or a page opened from another
// address, says nothing about whether it is running and keeps the plain "lost the connection" wording.
export function engineNotRunning(connection) {
    return connection?.engine_answers_after === false && connection.probe_timed_out !== true && connection.page_address === 'this-computer';
}
export function engineNotRunningText(t) { return t('Start it again from the FreeVideo launcher.', '请从 FreeVideo 启动器重新启动。'); }
// The read right after a lost connection was not refused but not answered either, on the computer the page runs
// on, within PROBE_TIMEOUT_MS: that is all the page knows. That FreeVideo is still running and busy is inferred, not
// measured. The notice goes away by itself when it answers again (the page keeps reading the queue).
export function engineNotResponding(connection) {
    return connection?.engine_answers_after === false && connection.probe_timed_out === true && connection.page_address === 'this-computer';
}
export function engineNotRespondingText(t) { return t('It may still be working.', '可能仍在处理中。'); }
// A read the engine did not answer: the status was a success but the body is a web page (a page shown while the
// engine restarts, or one put in front of it by a proxy or tunnel), not JSON. It is raised as the same kind of
// error as a lost connection, so retries, the delay between polls and the notice that clears itself apply
// unchanged. Only the status, the content type and the kind of body are kept; the body itself never is.
export async function readEngineJson(response) {
    // A reply object without a readable body text (a test double) is parsed as before.
    if (typeof response?.text !== 'function') return response.json();
    const text = await response.text();
    try { return JSON.parse(text); } catch (parse) {
        if (!(parse instanceof SyntaxError)) throw parse;
        const type = string(response.headers?.get?.('content-type')).split(';')[0].trim().toLowerCase().slice(0, 60) || 'none';
        const body = /^\s*</.test(text) ? 'an HTML page' : text.trim() ? 'text that is not JSON' : 'an empty body';
        const error = new TypeError('Failed to fetch: the engine address answered with a web page or text instead of FreeVideo data');
        error.details = `HTTP ${Number.isInteger(response.status) ? response.status : 'unknown'}, content type ${type}, body is ${body} (${text.length} characters).`;
        error.notEngineReply = true;
        throw error;
    }
}
// Which kind of address the page was opened from, as one word: a host name or number is never kept.
export function pageAddressKind(location = globalThis.location) {
    const host = string(location?.hostname).replace(/^\[|\]$/g, '').toLowerCase();
    if (!host) return 'unknown';
    if (host === 'localhost' || host === '::1' || /^127\./.test(host)) return 'this-computer';
    if (/^(?:10\.|192\.168\.|169\.254\.|172\.(?:1[6-9]|2\d|3[01])\.)/.test(host) || /^f[cd][0-9a-f]{2}:/.test(host) || host.endsWith('.local')) return 'local-network';
    return /^\d+(?:\.\d+){3}$/.test(host) || host.includes(':') ? 'other-address' : 'host-name';
}
// What a failed request can say about itself, read right after it failed: whether the browser is
// online, whether the engine answers a small read now, and what kind of address the page came from.
// One failed read tells an engine that has stopped from a request that alone was cut off.
// The wait is longer than the two seconds Windows can take to refuse a connection to a port nothing listens on, so a
// refusal (the engine has stopped) is never mistaken for a read nobody answered.
export const PROBE_TIMEOUT_MS = 5000;
export async function connectionFacts(api, {timeout = PROBE_TIMEOUT_MS, now = Date.now} = {}) {
    const facts = {online: globalThis.navigator?.onLine ?? null, page_hidden: globalThis.document?.hidden ?? null,
        page_address: pageAddressKind(), secure_page: globalThis.location?.protocol === 'https:'};
    const started = now();
    let timer;
    try {
        const reply = await Promise.race([api.fetchApi('/queue', {cache: 'no-store'}),
            new Promise((_, stop) => { timer = setTimeout(() => stop(new Error('timeout')), timeout); })]);
        facts.engine_answers_after = true; facts.http_status = Number.isInteger(reply?.status) ? reply.status : null;
    } catch (error) {
        facts.engine_answers_after = false;
        if (error?.message === 'timeout') facts.probe_timed_out = true;
    } finally { clearTimeout(timer); }
    facts.probe_ms = Math.max(0, Math.round(now() - started));
    return facts;
}
// A request that never reached the engine: read at once whether the engine answers now, so the report
// can tell a stopped engine from a cut request or an address the browser cannot use. Every way of
// submitting a run (one video, a chain of parts) ends here, so the report always carries the facts.
export async function addConnectionFacts(error, api) {
    if (error && typeof error === 'object' && isNetworkTypeError(error) && !error.connection)
        try { error.connection = await connectionFacts(api); } catch { /* The report only loses these facts. */ }
    return error;
}
// The sign-in proxy's own page script wraps fetch and XMLHttpRequest so changes carry the device's proof
// (access_proxy.PAGE_PROOF_SCRIPT); it names what it wraps, and that is what is checked.
const unwrapped = value => (typeof value === 'function' && value.freevideoProof && value.freevideoNative) || value;
export function nativeFetch(fetchFunction = globalThis.fetch) {
    try { fetchFunction = unwrapped(fetchFunction); return typeof fetchFunction === 'function' && /\[native code\]/.test(Function.prototype.toString.call(fetchFunction)); }
    catch { return false; }
}
const nativeXHR = () => {
    try {
        return ['open', 'send'].every(method => /\[native code\]/.test(Function.prototype.toString.call(unwrapped(XMLHttpRequest.prototype[method]))));
    } catch { return false; }
};
export function userScriptName(text) {
    const file = [...String(text).matchAll(/[^\s"'<>()[\]]+/g)]
        .map(match => match[0].split(/[?#]/)[0].replace(/:\d+(?::\d+)?$/, '').split(/[/\\]/).pop())
        .find(name => /^.+\.user\.js$/i.test(name));
    if (!file) return null;
    let decoded = file;
    try { decoded = decodeURIComponent(file); } catch { /* A malformed escape remains literal. */ }
    // Count Unicode characters, without splitting surrogate pairs.
    const chars = Array.from(decoded);
    return chars.length > 40 ? chars.slice(0, 20).join('') + '…' + chars.slice(-19).join('') : decoded;
}

// Keep only recent extension-related console errors. No normal logging or user
// data is retained, and an old failure must not label a later network outage.
const consoleEvidence = [];
let listening = false;
export function installExtensionEvidence() {
    if (listening || typeof window === 'undefined') return;
    listening = true;
    const original = console.error;
    console.error = function (...args) {
        try {
            const text = args.map(value => extensionErrorText(value)).join('\n');
            if (marker.test(text)) {
                consoleEvidence.push({at: Date.now(), text: text.slice(0, 8192)});
                if (consoleEvidence.length > 20) consoleEvidence.shift();
            }
        } catch { /* Never break logging. */ }
        return original.apply(this, args);
    };
}
// An extension frame or a user script, as a stack line names it.
const extensionFrame = /(?:chrome|moz|safari-web)-extension:\/\/|\.user\.js\b/i;
// The frame that names the culprit: a user script inside an extension first.
const namingFrame = text => {
    const lines = text.split(/\r?\n/);
    return lines.find(line => /chrome-extension:\/\/[a-p]{32}\//i.test(line) && /\.user\.js\b/i.test(line))
        || lines.find(line => /chrome-extension:\/\/[a-p]{32}\//i.test(line))
        || lines.find(line => extensionFrame.test(line)) || null;
};
// `scrub` removes text the request itself supplied (prompt, inputs) before the
// search, so an echoed input is never evidence.
export function detectBrowserExtension(error, {kind = 'unknown', known = null, blocked = false,
    logs = consoleEvidence.filter(row => Date.now() - row.at < 10000).map(row => row.text),
    fetchFunction = globalThis.fetch, scrub = text => text} = {}) {
    if (known || !['unknown', 'network', 'blocked'].includes(kind)) return null;
    const ownText = scrub(extensionErrorText(error));
    const logText = logs.map(value => scrub(extensionErrorText(value))).join('\n');
    const text = [ownText, logText].join('\n');
    const evidence = [];
    if (extensionFrame.test(text)) evidence.push('extension-stack');
    if (blocked || /ERR_BLOCKED_BY_CLIENT/i.test(text)) evidence.push('blocked-resource');
    if (isNetworkTypeError(error) && !nativeFetch(fetchFunction)) evidence.push('wrapped-fetch');
    if (!evidence.length) return null;
    // This error's own frame names the culprit. A recent console error is used
    // only when this error has none, and the script and extension always come
    // from one frame: never pair names from different sources.
    const frame = namingFrame(ownText) ?? namingFrame(logText);
    const id = frame?.match(/chrome-extension:\/\/([a-p]{32})\//i)?.[1]?.toLowerCase();
    return {evidence, extension: byId.get(id)?.name ?? null, script: frame ? userScriptName(frame) : null};
}

// A wrapped window.fetch alone does not say that the request was blocked: any script that
// wraps fetch makes it true, also while the engine is merely unreachable for a moment.
export const wrappedFetchOnly = result => result?.evidence?.length === 1 && result.evidence[0] === 'wrapped-fetch';

export const EXTENSION_COPY = Object.freeze({
    title: ['A browser extension is interfering with FreeVideo', '浏览器扩展干扰了 FreeVideo'],
    // English uses straight quotes: curly ones widen in the CJK font stack.
    both: ['The script "{script}" in the browser extension "{extension}" interfered with this page, so this action did not finish.',
        '浏览器扩展“{extension}”里的脚本“{script}”干扰了页面，这次操作未完成。'],
    extension: ['The browser extension "{extension}" interfered with this page, so this action did not finish.',
        '浏览器扩展“{extension}”干扰了页面，这次操作未完成。'],
    unknown: ['A browser extension interfered with this page, so this action did not finish.',
        '浏览器里的某个扩展干扰了页面，这次操作未完成。'],
    // The browser says a client blocked the file: an ad-blocking extension, though not which one.
    blocked: ['An ad-blocking extension in this browser, such as uBlock Origin, AdGuard or Adblock Plus, blocked one of FreeVideo\'s page files, so the page cannot work properly.',
        '浏览器里的广告拦截类扩展（例如 uBlock Origin、AdGuard、Adblock Plus）拦下了 FreeVideo 的页面文件，页面无法正常运行。'],
    manager: ['a user script manager', '用户脚本管理器'],
    choose: ['Choose one of these, then reload the page:', '请任选一种做法，然后刷新页面：'],
    steps: [
        ['Turn the extension off for this page, or set its site access to "On click".', '在这个页面关闭这个扩展，或把它的网站访问权限改成“点击时”。'],
        ["Add this page's address {address} to the extension's exclusion list or allowlist.", '把这个页面的地址 {address} 加进扩展的排除列表或白名单。'],
        ['Open FreeVideo in a window without extensions, such as a private window, or in another browser.', '用不运行扩展的窗口（例如无痕窗口）或另一个浏览器打开 FreeVideo。'],
    ],
});
export function browserExtensionAdvice(result, t, {blocked = false, host = globalThis.location?.host || ''} = {}) {
    const extension = result.extension ? t(...result.extension) : t(...EXTENSION_COPY.manager);
    const template = result.script ? EXTENSION_COPY.both : result.extension ? EXTENSION_COPY.extension
        : blocked || result.evidence?.includes('blocked-resource') ? EXTENSION_COPY.blocked : EXTENSION_COPY.unknown;
    const summary = t(...template).replace(/\{(extension|script)\}/g, (_, key) => key === 'extension' ? extension : result.script);
    return {kind: 'browser-extension', title: t(...EXTENSION_COPY.title), summary,
        action: t(...EXTENSION_COPY.choose), steps: EXTENSION_COPY.steps.map(row => t(...row)), host};
}
export function extensionSteps(advice) {
    const list = document.createElement('ol'); list.className = 'fv-extension-steps';
    Object.assign(list.style, {paddingLeft: '24px', margin: '8px 0', lineHeight: '1.6'});
    for (const text of advice.steps) {
        const row = document.createElement('li'); row.style.margin = '8px 0';
        if (text.includes('{address}')) {
            const [before, after] = text.split('{address}');
            const code = document.createElement('code'); code.textContent = advice.host;
            Object.assign(code.style, {fontFamily: 'monospace', userSelect: 'all', background: '#ffffff12', padding: '1px 4px', borderRadius: '3px'});
            row.append(document.createTextNode(before), code, document.createTextNode(after));
        } else row.textContent = text;
        list.append(row);
    }
    return list;
}

// Only the queue controller's read-only GETs opt into this fallback. POSTs,
// including cancellation, cannot enter it. Preserve apiURL and the headers
// fetchApi adds (Comfy-User); options are passed in explicitly so mutations to
// the header object by fetchApi also survive.
// The representative sniffer can also replace XHR.open: real-browser testing
// showed both transports fail then. If open/send is wrapped, only show advice;
// this page's alternative transport is no longer a reliable fallback.
export async function fetchQueueRead(api, path, options = {}) {
    const request = {...options, headers: new Headers(options.headers)};
    try { return await api.fetchApi(path, request); }
    catch (error) {
        if ((options.method || 'GET').toUpperCase() !== 'GET' || !/^\/(?:queue(?:\?|$)|history(?:[/?]|$))/.test(path)
            || !isNetworkTypeError(error) || !detectBrowserExtension(error)
            || typeof XMLHttpRequest === 'undefined') throw error;
        if (!nativeXHR()) {
            error.details = [string(error.details), 'XMLHttpRequest fallback not attempted: open/send is wrapped by page code.'].filter(Boolean).join('\n');
            throw error;
        }
        try {
            const response = await new Promise((resolve, reject) => {
                const xhr = new XMLHttpRequest();
                xhr.open('GET', api.apiURL(path), true);
                request.headers.set('Comfy-User', api.user ?? '');
                // fetchApi defaults to no-cache; XHR has no cache option.
                if (!request.headers.has('Cache-Control')) request.headers.set('Cache-Control', options.cache === 'no-store' ? 'no-store' : 'no-cache');
                for (const [name, value] of request.headers) xhr.setRequestHeader(name, value);
                xhr.withCredentials = options.credentials === 'include';
                xhr.timeout = 10000;
                const abort = () => xhr.abort();
                const finish = () => options.signal?.removeEventListener('abort', abort);
                xhr.onload = () => {
                    finish();
                    if (!xhr.status) { reject(new TypeError('Failed to fetch with XMLHttpRequest')); return; }
                    try {
                        const headers = new Headers();
                        for (const line of xhr.getAllResponseHeaders().trim().split(/[\r\n]+/)) {
                            const colon = line.indexOf(':');
                            if (colon > 0) headers.append(line.slice(0, colon), line.slice(colon + 1).trim());
                        }
                        resolve(new Response([204, 205, 304].includes(xhr.status) ? null : xhr.responseText,
                            {status: xhr.status, statusText: xhr.statusText, headers}));
                    } catch (failure) { reject(failure); }
                };
                xhr.onerror = xhr.ontimeout = xhr.onabort = () => { finish(); reject(new TypeError('Failed to fetch with XMLHttpRequest')); };
                if (options.signal?.aborted) { reject(new DOMException('Aborted', 'AbortError')); return; }
                options.signal?.addEventListener('abort', abort, {once: true});
                try { xhr.send(); } catch (failure) { finish(); reject(failure); }
            });
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            return response;
        } catch (retryError) {
            // Preserve the actual extension frame in the first exception.
            // A successful fallback never publishes/logs the fetch failure.
            error.details = [string(error.details), `XMLHttpRequest retry failed: ${retryError.name}: ${retryError.message}`].filter(Boolean).join('\n');
            throw error;
        }
    }
}
installExtensionEvidence();

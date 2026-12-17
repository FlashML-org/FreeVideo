// One sentence a person can act on for any caught error. Text FreeVideo wrote for people (already in the user's
// language) is kept; what only a browser or a program would say (“Failed to fetch”, “Unexpected token '<'”, an
// error code, “HTTP 500”) is replaced by the cause in plain words and what to do next. The raw text stays in the
// error itself for reports and technical details.
import {browserExtensionAdvice, connectionLostText, detectBrowserExtension, isNetworkTypeError, wrappedFetchOnly} from './browser_extension.js';

// Wording a browser, a JavaScript engine or a server produces, never FreeVideo's own sentences.
const RAW = [
    /^(?:[A-Z][A-Za-z]*)?(?:Error|Exception)\b|\[(?:Errno|WinError) -?\d+\]/,  // TypeError…, OSError, [Errno 28]
    /Failed to fetch|fetch failed|NetworkError|network request failed|Load failed|ERR_[A-Z_]+/i,
    /Unexpected (?:token|end of (?:JSON )?input|non-whitespace)|is not valid JSON|JSON\.parse|JSON at position/i,
    /Cannot read propert|Cannot set propert|is not a function|is not defined|is not iterable|undefined is not|null is not/,
    /^(?:HTTP\s*)?\d{3}(?:\s+[A-Za-z ]+)?$/i,
    /^[a-z][a-z0-9]*(?:[_.:-][a-z0-9]+)+$/,  // a code such as editor_request or generation_failed
    /^\[object \w+\]$|Traceback \(most recent call last\)|\bat (?:\S+ \()?\S*[/.]\S*:\d+:\d+\)?$/m,
];
export const isRawErrorText = text => RAW.some(pattern => pattern.test(String(text).trim()));

const statusOf = error => {
    const status = Number(error?.status ?? error?.response?.status);
    if (Number.isInteger(status) && status >= 100 && status < 600) return status;
    const said = /\bHTTP\s*(\d{3})\b/.exec(typeof error === 'string' ? error : String(error?.message ?? ''));
    return said ? Number(said[1]) : null;
};

export function userMessage(error, t, fallback = t('Did not finish. Try again.', '未完成，请重试。')) {
    if (error == null || error === '') return fallback;
    const network = isNetworkTypeError(error) || error?.notEngineReply === true;
    // A recent console line from an extension is weighed only when this error is itself a failed request;
    // otherwise only this error's own text and stack can name an extension.
    const extension = detectBrowserExtension(error, network ? {} : {logs: []});
    if (extension && !wrappedFetchOnly(extension)) return browserExtensionAdvice(extension, t).summary;
    if (network) return connectionLostText(t);
    const status = statusOf(error);
    if (error?.name === 'SyntaxError') {
        return status ? t('FreeVideo sent a reply this page could not read (HTTP {status}). Try again; if it still fails, report the problem.',
            'FreeVideo 的回复无法读取（HTTP {status}）。请重试；仍然失败时，请提交问题。', { status })
            : t('FreeVideo sent a reply this page could not read. Try again; if it still fails, report the problem.',
                'FreeVideo 的回复无法读取。请重试；仍然失败时，请提交问题。');
    }
    const said = (typeof error === 'string' ? error : typeof error?.message === 'string' ? error.message : '').trim();
    if (said && !isRawErrorText(said)) return said;
    return status ? t('FreeVideo returned an error (HTTP {status}). ', 'FreeVideo 返回了错误（HTTP {status}）。', { status }) + fallback : fallback;
}

// The cause a failed request gave, as one sentence for the middle of another ('' when it said nothing a person can read):
// what userMessage says for a caught error, or the HTTP status of a reply (a Response, or {ok, status}) that was not OK.
export function causeSentence(value, t) {
    const reply = value && typeof value === 'object' && !(value instanceof Error) && 'ok' in value && 'status' in value;
    const said = (reply ? value.ok || !Number.isInteger(Number(value.status)) ? ''
        : t('FreeVideo returned an error (HTTP {status}). ', 'FreeVideo 返回了错误（HTTP {status}）。', { status: Number(value.status) })
        : userMessage(value, t, '')).trim();
    return said && !/[.。!?！？]$/.test(said) ? said + t('.', '。') : said;
}

// "Could not stop", with the cause when there is one. `again`: 'click' where the same key is pressed again, else "Try again".
export function stopFailedText(value, t, again = 'try') {
    const cause = causeSentence(value, t);
    if (again === 'click') return cause ? t('Could not stop: {cause} Click again; if it keeps failing, report the problem.', '未能停止：{cause}请再点一次；仍然失败时，请提交问题。', { cause })
        : t('Could not stop. Click again; if it keeps failing, report the problem.', '未能停止。请再点一次；仍然失败时，请提交问题。');
    return cause ? t('Could not stop: {cause} Try again; if it keeps failing, report the problem.', '没有停止成功：{cause}请重试；仍然失败时，请提交问题。', { cause })
        : t('Could not stop. Try again; if it keeps failing, report the problem.', '没有停止成功。请重试；仍然失败时，请提交问题。');
}

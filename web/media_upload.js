// One media file into ComfyUI's input folder through FreeVideo's streaming upload; every upload place shares it.
import { isChinese, translator } from './i18n.js';
const cn = isChinese();
const text = translator(cn);
// The page's background loading of works (work_media.js) waits while an upload runs.
const uploadRunning = active => { try { globalThis.dispatchEvent?.(new CustomEvent('freevideo-upload', {detail: {active}})); } catch { /* no page */ } };
// The server's limit; a bigger file is turned away before a byte is sent.
export const MAX_UPLOAD_BYTES = 2 * 1024 ** 3;
// name: the user's own name for the file, so a refused one says which file it was and why.
const failures = (name = '') => ({
    too_large: text('This file is over 2 GiB. Trim or compress it, then try again.', '文件超过 2 GiB，请先剪短或压缩后再上传。'),
    empty: text('This file is empty. Choose another file.', '这个文件是空的，请换一个文件。'),
    // A file with no name of its own (a Blob) cannot be named: the plain request for a kind it takes.
    unsupported: name ? text('FreeVideo cannot use "{name}": this file type is not supported. Use a PNG, JPEG or WebP image, an MP4, MOV or WebM video, or WAV or MP3 audio.',
        '无法使用“{name}”：不支持这种文件类型。请改用 PNG、JPEG 或 WebP 图片，MP4、MOV 或 WebM 视频，或 WAV 或 MP3 音频。', {name})
        : text('Choose an image, video or audio file', '请选择图片、视频或音频文件'),
    multiple: text('Upload one file at a time.', '一次只能上传一个文件。'),
    invalid: text('This file name cannot be used. Rename the file and try again.', '这个文件名不能使用，请改名后再试。'),
    disk_full: text('The upload stopped: the disk is full. Free some space, then try again.', '上传中断：磁盘空间不足，请清理出空间后重试。'),
    not_writable: text('The upload stopped: the input folder cannot be written to. Check its write permission, then try again.', '上传中断：输入文件夹无法写入，请检查它的写入权限后重试。'),
});
const generic = () => text('The upload did not finish. Try again.', '上传未完成，请重试。');
// A request that never answers is cut off, so the pickers unlock and the failure line shows: two minutes plus four seconds per MiB, so a slow link is not mistaken for a hang.
export const uploadTimeoutMs = size => 120000 + Math.ceil(size / 1024 ** 2) * 4000;
// With a progress callback the body goes through XMLHttpRequest, whose upload events report the bytes sent; fetch has none.
function sendWithProgress(api, body, onProgress, timeoutMs) {
    return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open('POST', api.apiURL('/freevideo/media/upload'), true);
        const proof = globalThis.__freevideoProof?.();  // through the sign-in proxy (web/proxy_proof.js)
        if (proof) xhr.setRequestHeader('X-FreeVideo-CSRF', proof);
        xhr.setRequestHeader('Comfy-User', api.user ?? '');
        xhr.timeout = timeoutMs;
        xhr.upload.onprogress = event => { if (event.lengthComputable && event.total > 0) onProgress(Math.min(1, event.loaded / event.total)); };
        xhr.onload = () => {
            let result = {};
            try { result = JSON.parse(xhr.responseText); } catch { /* an unreadable reply is handled by the status */ }
            resolve({ok: xhr.status >= 200 && xhr.status < 300, json: async () => result});
        };
        xhr.onerror = xhr.ontimeout = xhr.onabort = () => reject(new TypeError('Failed to fetch'));
        xhr.send(body);
    });
}
// What a media item is called on screen: its card's name, the name the user's file had (kept with the item, since an
// engine that stores one copy per content gives the file a plain name), or the stored file's own name.
export const mediaName = row => row?.cast?.name || row?.name || String(row?.source || row?.file || '').split('/').pop();
// The engine knows a file's kind by its name's extension (comfy_assets.EXTENSIONS). A file whose name has none of those
// but whose type says what it is (a JPEG saved as .jfif, a picture dragged from a web page with no extension) goes
// under its name with the extension of its type; any other file goes as it is.
const KNOWN = /\.(png|jpe?g|webp|bmp|tiff?|mp4|mov|webm|mkv|m4v|wav|mp3|flac|ogg|m4a|aac|opus)$/i;
const EXTENSION_OF = {'image/jpeg': '.jpg', 'image/pjpeg': '.jpg', 'image/png': '.png', 'image/webp': '.webp', 'image/bmp': '.bmp',
    'image/tiff': '.tif', 'video/mp4': '.mp4', 'video/quicktime': '.mov', 'video/webm': '.webm', 'video/x-matroska': '.mkv',
    'video/x-m4v': '.m4v', 'audio/wav': '.wav', 'audio/x-wav': '.wav', 'audio/wave': '.wav', 'audio/mpeg': '.mp3', 'audio/flac': '.flac',
    'audio/x-flac': '.flac', 'audio/ogg': '.ogg', 'audio/mp4': '.m4a', 'audio/x-m4a': '.m4a', 'audio/aac': '.aac', 'audio/opus': '.opus'};
// A file's name as a sentence shows it: a long one cut in the middle to about `most` characters, its extension kept
// (IMG_20261130…sheet.gif), so the reason after it is read too; the whole name goes to screen readers (error.spoken).
export function shortFileName(name, most = 24) {
    const chars = Array.from(String(name ?? ''));
    if (chars.length <= most) return chars.join('');
    const extension = Array.from(/\.[^.\s]{1,8}$/.exec(chars.join(''))?.[0] ?? '');
    const tail = Math.max(9, extension.length + 4), head = Math.max(1, most - 3 - tail);
    return chars.slice(0, head).join('') + '…' + chars.slice(-tail).join('');
}
// The refused file's name as a message shows it (Lane): cut short, and held on one line with the quote marks around it
// (and the spaces inside French guillemets) in an inline-block span that does not wrap, so a line never breaks inside
// the name. The text node of `element` holding the name is split around it. Returns the span, or null.
const QUOTES = /["'\u2018\u2019\u201c\u201d\u201e\u00ab\u00bb\u300c\u300d\u00a0\u202f]/;
export function holdFileName(element, name) {
    const short = shortFileName(name), doc = element?.ownerDocument;
    if (!short || !doc) return null;
    const walker = doc.createTreeWalker(element, 4);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        const at = node.data.indexOf(short);
        if (at < 0) continue;
        let start = at, end = at + short.length;
        while (start > 0 && QUOTES.test(node.data[start - 1])) start--;
        while (end < node.data.length && QUOTES.test(node.data[end])) end++;
        const held = node.splitText(start);
        held.splitText(end - start);
        const span = doc.createElement('span');
        span.className = 'fv-held-name'; span.style.display = 'inline-block'; span.style.whiteSpace = 'nowrap';
        span.textContent = held.data;
        held.replaceWith(span);
        return span;
    }
    return null;
}
export function uploadFile(file) {
    const name = typeof file?.name === 'string' ? file.name : '';
    const extension = EXTENSION_OF[String(file?.type || '').toLowerCase()];
    if (KNOWN.test(name) || !extension || typeof File !== 'function' || !(file instanceof Blob)) return file;
    // Only a last part that looks like an extension (1 to 5 letters or digits, at least one a letter: .jfif, .jpe) is
    // replaced; any other name ("Screenshot 2024.11.30", "images") keeps all of itself and gains the extension.
    const stem = name.replace(/\.(?=[^.]*[A-Za-z])[A-Za-z0-9]{1,5}$/, '') || 'file';
    return new File([file], stem + extension, {type: file.type, lastModified: file.lastModified});
}
export async function uploadMedia(api, file, {onProgress = null, timeoutMs = uploadTimeoutMs(file.size)} = {}) {
    const name = typeof file?.name === 'string' ? file.name : '', found = failures(shortFileName(name));
    if (file.size > MAX_UPLOAD_BYTES) throw new Error(found.too_large);
    if (file.size === 0) throw new Error(found.empty);
    const body = new FormData(); body.append('file', uploadFile(file));
    let response, result = {};
    const abort = new AbortController(), timer = setTimeout(() => abort.abort(), timeoutMs);
    uploadRunning(true);
    try {
        response = onProgress && typeof api.apiURL === 'function' && typeof XMLHttpRequest !== 'undefined'
            ? await sendWithProgress(api, body, onProgress, timeoutMs)
            : await api.fetchApi('/freevideo/media/upload', {method: 'POST', body, signal: abort.signal});
        result = await response.json();
    } catch { if (!response || response.ok) throw new Error(generic()); }
    finally { clearTimeout(timer); uploadRunning(false); }
    if (!response.ok) {
        const code = typeof result?.code === 'string' ? result.code : undefined, error = new Error(found[code] || generic());
        // The refusal names the file cut short (holdFileName keeps it on one line); screen readers get the sentence with the whole name.
        if (code === 'unsupported' && name) {
            error.fileName = name;
            if (shortFileName(name) !== name) error.spoken = failures(name).unsupported;
        }
        throw Object.assign(error, {code});
    }
    return result;
}

// Send the redacted diagnostic report as a GitHub issue: the report menu's
// entry, and a tip above that menu after a finished video, shown until the
// user closes it once.
import { skin } from './glass/library.js';
const ISSUE_FORM = 'https://github.com/FlashML-org/FreeVideo/issues/new';
const TIP_KEY = 'freevideo.report-tip';

const gb = bytes => Number.isFinite(bytes) && bytes > 0 ? Math.round(bytes / 2 ** 30) : null;

// A 404 means the server no longer keeps this run's report (FreeVideo restarted, or many runs followed):
// asking again cannot bring it back, so the button says so and stays off, with nothing to report.
export const REPORT_GONE = ['Report expired', '报告已过期'];
export const reportFetchError = response => Object.assign(new Error('Report unavailable'), {gone: response?.status === 404});

// A saved video's own report, by the number its record carries (the library's summary, a recent video's record):
// the same redacted export the run's Download report gives, so the file is the same whichever place it came from.
export const reportToken = value => (typeof value === 'string' && /^[a-f0-9]{32}$/.test(value) ? value : null);
export async function downloadSavedReport(token, fetchApi = path => fetch(path)) {
    const id = reportToken(token);
    if (!id) throw Object.assign(new Error('Report unavailable'), {gone: true});
    const response = await fetchApi(`/freevideo/report/${id}`);
    if (!response.ok) throw reportFetchError(response);
    return saveReport(await response.blob());
}

// The issue form, prefilled from the redacted report. The report carries no
// prompt, reference or video, so neither does the address.
export function reportIssueURL(report, productVersion = null) {
    const analysis = report?.analysis || {};
    const hardware = analysis.hardware || {};
    const geometry = analysis.geometry || {};
    const gpu = String(hardware.gpu_name || '').replace(/^NVIDIA\s+(GeForce\s+)?/i, '').trim();
    // Cards are sold in whole gigabytes; installed RAM shows a little under
    // its size, so it keeps a decimal rather than rounding down a size.
    const vram = gb(hardware.vram_total);
    const ram = Number.isFinite(hardware.ram_total) && hardware.ram_total > 0
        ? (hardware.ram_total / 2 ** 30).toFixed(1).replace(/\.0$/, '') : null;
    const card = gpu ? gpu + (vram ? ` ${vram} GB` : '') : '';
    const seconds = geometry.frames && geometry.fps ? Math.round(geometry.frames / geometry.fps * 10) / 10 : null;
    const video = [geometry.width && geometry.height ? `${geometry.width}×${geometry.height}` : '',
                   seconds ? `${seconds} s` : ''].filter(Boolean).join(' · ');
    const total = report?.summary?.request_seconds;
    const fields = {
        template: 'report.yml',
        title: ['[Report]', [card, video].filter(Boolean).join(' · ')].join(' ').trim(),
        version: [productVersion ? `v${productVersion}` : '', analysis.version ? `(${analysis.version})` : ''].filter(Boolean).join(' '),
        hardware: [card, ram ? `${ram} GB RAM` : '', hardware.system || ''].filter(Boolean).join(' · '),
        request: video,
        timing: Number.isFinite(total) && total > 0 ? `${Math.round(total)} s` : '',
    };
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(fields)) if (value) params.set(key, value);
    return `${ISSUE_FORM}?${params}`;
}

// Each download is named by when it was saved, so saving reports again never
// leaves "video.debug (1).json"-style copies; the card names the file just saved.
let savedName = null;
export function reportFileName(date = new Date(), extension = 'json') {
    const pad = value => String(value).padStart(2, '0');
    return `FreeVideo-report-${date.getFullYear()}${pad(date.getMonth() + 1)}${pad(date.getDate())}`
        + `-${pad(date.getHours())}${pad(date.getMinutes())}${pad(date.getSeconds())}.${extension}`;
}

// A report larger than this is saved as a zip with the same name.
export const ZIP_THRESHOLD = 512 * 1024;

const CRC_TABLE = (() => {
    const table = new Uint32Array(256);
    for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; table[n] = c >>> 0; }
    return table;
})();
function crc32(bytes) {
    let c = 0xffffffff;
    for (let i = 0; i < bytes.length; i++) c = CRC_TABLE[(c ^ bytes[i]) & 0xff] ^ (c >>> 8);
    return (c ^ 0xffffffff) >>> 0;
}
async function deflate(bytes) {
    if (typeof CompressionStream !== 'function') return null;
    try {
        const stream = new Blob([bytes]).stream().pipeThrough(new CompressionStream('deflate-raw'));
        return new Uint8Array(await new Response(stream).arrayBuffer());
    } catch { return null; }
}

// One file in a zip: deflated when the browser can, stored otherwise.
export async function zipReport(blob, name) {
    const data = new Uint8Array(await blob.arrayBuffer());
    const packed = await deflate(data);
    const body = packed && packed.length < data.length ? packed : data, method = body === data ? 0 : 8;
    const file = new TextEncoder().encode(name), crc = crc32(data);
    const local = new DataView(new ArrayBuffer(30)), central = new DataView(new ArrayBuffer(46)), end = new DataView(new ArrayBuffer(22));
    local.setUint32(0, 0x04034b50, true); local.setUint16(4, 20, true); local.setUint16(6, 0x0800, true); local.setUint16(8, method, true);
    local.setUint16(12, 0x21, true); // 1980-01-01, so the file is the same each time
    local.setUint32(14, crc, true); local.setUint32(18, body.length, true); local.setUint32(22, data.length, true); local.setUint16(26, file.length, true);
    central.setUint32(0, 0x02014b50, true); central.setUint16(4, 20, true); central.setUint16(6, 20, true); central.setUint16(8, 0x0800, true);
    central.setUint16(10, method, true); central.setUint16(14, 0x21, true); central.setUint32(16, crc, true);
    central.setUint32(20, body.length, true); central.setUint32(24, data.length, true); central.setUint16(28, file.length, true);
    const centralSize = 46 + file.length, centralStart = 30 + file.length + body.length;
    end.setUint32(0, 0x06054b50, true); end.setUint16(8, 1, true); end.setUint16(10, 1, true);
    end.setUint32(12, centralSize, true); end.setUint32(16, centralStart, true);
    return new Blob([local, file, body, central, file, end], {type: 'application/zip'});
}

// Saves the report; a large one goes into a zip first. Resolves to the file name.
export async function saveReport(blob) {
    const date = new Date();
    let name = reportFileName(date), out = blob;
    if (blob.size > ZIP_THRESHOLD) {
        try { out = await zipReport(blob, name); name = reportFileName(date, 'zip'); } catch { out = blob; }
    }
    const url = URL.createObjectURL(out);
    savedName = name;
    const link = document.createElement('a'); link.href = url; link.download = savedName;
    document.body.append(link); link.click(); link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    return savedName;
}

// Open the prefilled form, saving the report first unless the user just
// downloaded it; GitHub cannot take a file from a link, so the user drags the
// saved file in. Resolves to the form's address.
export async function reportIssue(fetchReport, productVersion = null, {save = true, open = url => window.open(url, '_blank', 'noopener')} = {}) {
    const blob = await fetchReport();
    if (save) await saveReport(blob);
    let report = null;
    try { report = JSON.parse(await blob.text()); } catch { /* The form still opens, without prefilled fields. */ }
    const address = reportIssueURL(report, productVersion);
    open(address);
    return address;
}

export function reportTipClosed() {
    try { return localStorage.getItem(TIP_KEY) === '1'; } catch { return false; }
}

function closeForGood() {
    try { localStorage.setItem(TIP_KEY, '1'); } catch { /* Shown again after the next video. */ }
}

const el = (tag, cls, text) => {
    const e = document.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text;
    return e;
};

const ICON = {
    report: '<path d="M9.5 2H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h6a1 1 0 0 0 1-1V4.5L9.5 2Z"/><path d="M9.5 2v2.5H12M6.5 8h3M6.5 10.5h3"/>',
    done: '<path d="m3.8 8.4 2.7 2.7 5.7-6"/>',
    close: '<path d="m4.5 4.5 7 7m0-7-7 7"/>',
    external: '<path d="M6.5 3.5h-3v9h9v-3M9 2.5h4.5V7M13.5 2.5 7.5 8.5"/>',
    lock: '<rect x="3.5" y="7" width="9" height="6.5" rx="1.5"/><path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2"/>',
    globe: '<circle cx="8" cy="8" r="5.7"/><path d="M2.3 8h11.4M8 2.3c1.6 1.6 2.3 3.5 2.3 5.7S9.6 12.1 8 13.7C6.4 12.1 5.7 10.2 5.7 8S6.4 3.9 8 2.3Z"/>',
};
const glyph = (name, cls = 'fv-report-tip-glyph') => {
    const span = el('span', cls); span.setAttribute('aria-hidden', 'true');
    span.innerHTML = `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">${ICON[name]}</svg>`;
    return span;
};

const reducedMotion = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches;

// A card on its own row under the result's action bar, so it never covers the
// video, with a notch under the Report button. It opens and closes by height,
// so the picture above eases instead of jumping. `mode` is 'invite' (after a
// finished video: Submit saves the report too) or 'downloaded' (the user just
// saved it: Submit only opens the form). `submit` resolves to the form's
// address; `onHide` runs when the user closes the card, not on a redraw;
// `animate: false` redraws a card that was already showing.
// The 'downloaded' card already showing under `bar`, if any. A second press on
// Report moves focus to its button instead of saving another copy of the report.
export function focusReportTip(bar) {
    const tip = bar?.parentElement?.querySelector(':scope > .fv-report-tip-downloaded:not(.fv-report-tip-leaving)');
    if (!tip) return false;
    tip.querySelector('.fv-action-primary, .fv-action')?.focus({preventScroll: true});
    return true;
}
export function hideReportTip(bar) {
    bar?.parentElement?.querySelector(':scope > .fv-report-tip:not(.fv-report-tip-leaving)')?.remove();
}

export function showReportTip(bar, anchor, t, {mode = 'invite', submit, onHide = null, animate = true, lead: leadText = '', proceed = null} = {}) {
    skin();
    bar.parentElement.querySelector(':scope > .fv-report-tip:not(.fv-report-tip-leaving)')?.remove();
    // Under a result in a view, the invitation is no card at all: its one sentence lives in the Report button's hover
    // line, so nothing pops over the prompt box, the console or another view. Failure cards and chat keep the card.
    const underResult = Boolean(anchor.closest('dialog.fv-studio')) && !bar.closest('.fv-failure, .fv-chat-job, .fv-cg-note');
    if (mode === 'invite' && underResult) {
        anchor.dataset.fvTipName = t('Download report', '下载报告');
        anchor.dataset.fvTipUse = t('Save the report; sharing it gets this computer optimized', '保存诊断报告，提交可获专门优化');
        return null;
    }
    // A report saved from a result or from the status line under it says so in the shared notice under the top bar (it
    // takes no room and its button is always reachable); the page under the result has too little height for a card
    // between it and the console, which would cover it.
    if (mode === 'downloaded' && underResult && bar.closest('.fv-result-links, .fv-status')) {
        onHide?.();
        import('./notifications.js').then(({toast}) => toast(t('Diagnostic report downloaded', '诊断报告已下载'), {tone: 'ok', action: {
            label: t('Go to feedback page', '前往反馈页面提交'), use: t('Open the feedback page to attach the report', '打开反馈页面，附上报告提交'),
            run: async () => {
                try { await submit(); }
                catch (error) { toast(error?.gone ? t(...REPORT_GONE) : t('The report is unavailable. Try again.', '报告暂不可用，请重试。'), {tone: 'warn'}); }
            }}})).catch(() => {});
        return null;
    }
    // Chinese keeps each clause whole where it fits (keep-all in result_actions.css). Only a clause too long for a
    // narrow line gets word boundaries (Intl.Segmenter), so it breaks between two words, never before its comma.
    const words = text => {
        if (typeof Intl?.Segmenter !== 'function') return [text];
        const parts = [];
        for (const run of text.split(/(?<=[，。、；：！？」])/)) {
            if ((run.match(/[\u4e00-\u9fff]/g) || []).length <= 12) { parts.push(run); continue; }
            let first = true;
            for (const {segment} of new Intl.Segmenter('zh', {granularity: 'word'}).segment(run)) {
                if (!first && /^[\u4e00-\u9fff]/.test(segment) && !/[“「（《‘『【(]$/.test(String(parts.at(-1)))) parts.push(document.createElement('wbr'));
                parts.push(segment); first = false;
            }
        }
        return parts;
    };
    const tip = el('div', 'fv-report-tip'); tip.setAttribute('role', 'region');
    tip.setAttribute('aria-label', t('Send the diagnostic report', '提交诊断报告'));
    const card = el('div', 'fv-report-tip-card');
    const mark = el('span', 'fv-report-tip-mark'); mark.setAttribute('aria-hidden', 'true');
    const text = el('div', 'fv-report-tip-text');
    const title = el('strong', 'fv-report-tip-title');
    const lead = el('p', 'fv-report-tip-lead');
    const note = el('small', 'fv-report-tip-note'), seen = el('small', 'fv-report-tip-note');
    // `fv-actions` lends the row the result bar's button styles.
    const row = el('div', 'fv-report-tip-actions fv-actions');
    const close = el('button', 'fv-report-tip-close'); close.type = 'button'; close.setAttribute('aria-label', t('Close', '关闭'));
    close.append(glyph('close'));
    const hide = () => {
        anchor.classList.remove('fv-report-attention'); onHide?.();
        if (reducedMotion() || typeof tip.animate !== 'function' || !tip.isConnected) { tip.remove(); return; }
        tip.classList.add('fv-report-tip-leaving');
        tip.animate([{maxHeight: `${tip.offsetHeight}px`, paddingTop: '6px', opacity: 1}, {maxHeight: '0px', paddingTop: '0px', opacity: 0}],
            {duration: 240, easing: 'cubic-bezier(.4,0,.2,1)', fill: 'forwards'}).finished.then(() => tip.remove(), () => tip.remove());
    };
    // The advice card is no invitation: closing it leaves the later invitations alone.
    const dismiss = () => { if (mode !== 'advice') closeForGood(); hide(); };
    // Leaving by hand returns focus to the Report button, as Esc does.
    const leave = () => { dismiss(); anchor.focus(); };
    close.onclick = leave;
    function sent(address) {
        tip.classList.add('fv-report-tip-sent'); anchor.classList.remove('fv-report-attention');
        mark.replaceChildren(glyph('done'));
        title.textContent = t('Last step', '最后一步');
        lead.replaceChildren(...words(savedName?.endsWith('.zip')
            ? t('The report is large, so it was saved as {savedName}. Please drag it into "Diagnostic report", then select Submit new issue.',
                '报告较大，已保存为 {savedName}。请将它拖入「诊断报告」，再点击 Submit new issue。', { savedName })
            : savedName
            ? t('Please drag {savedName} into "Diagnostic report", then select Submit new issue.',
                '请将 {savedName} 拖入「诊断报告」，再点击 Submit new issue。', { savedName })
            : t('Please drag the downloaded report into "Diagnostic report", then select Submit new issue.',
                '请将下载的诊断报告拖入「诊断报告」，再点击 Submit new issue。')));
        const link = el('a', null, t("Page didn't open? Open the feedback page", '页面没有打开？点此前往反馈页面'));
        link.href = address; link.target = '_blank'; link.rel = 'noopener';
        note.replaceChildren(link); seen.remove();
        const done = el('button', 'fv-action fv-action-secondary', t('Done', '完成')); done.type = 'button';
        done.onclick = leave;
        row.replaceChildren(done);
        close.remove();
        done.focus({preventScroll: true});
    }
    if (mode !== 'advice') mark.append(glyph('report'));
    if (mode === 'advice') {
        // A known error with its own advice: the advice first, then the way on to the feedback page.
        tip.classList.add('fv-report-tip-advice');
        lead.replaceChildren(...words(leadText));
        const next = el('button', 'fv-action fv-action-primary'); next.type = 'button';
        next.append(el('span', null, t('Continue to feedback', '继续反馈')), glyph('external'));
        next.onclick = () => { hide(); proceed?.(); };
        row.append(next);
        text.append(lead);
        card.append(text, row, close);
        tip.append(card);
        tip.addEventListener('keydown', event => {
            if (event.key !== 'Escape') return;
            event.preventDefault(); event.stopPropagation(); leave();
        });
        bar.after(tip);
        const place = anchor.getBoundingClientRect(), shape = card.getBoundingClientRect();
        tip.style.setProperty('--fv-tip-notch', `${Math.max(18, Math.min(shape.width - 18, place.left + place.width / 2 - shape.left))}px`);
        if (animate && !reducedMotion() && typeof tip.animate === 'function') {
            tip.animate([{maxHeight: '0px', paddingTop: '0px', opacity: 0}, {maxHeight: `${tip.offsetHeight}px`, paddingTop: '6px', opacity: 1}],
                {duration: 340, easing: 'cubic-bezier(.22,1,.36,1)'});
        }
        next.focus({preventScroll: true});
        return tip;
    }
    if (mode === 'downloaded') {
        tip.classList.add('fv-report-tip-downloaded');
        title.textContent = t('Diagnostic report downloaded', '诊断报告已下载');
    } else {
        title.textContent = t('Share a diagnostic report?', '欢迎提交诊断报告');
    }
    lead.replaceChildren(...words(leadText || t("We'll optimize specifically for your setup, and it helps other users too.",
        '我们会针对你的设备专门优化，也能帮助其他用户。')));
    // A downloaded report: the dialog under it already ends with the ask to send it (s9-01e frame), so the card has no lead of its own.
    lead.hidden = mode === 'downloaded' && !leadText;
    note.append(glyph('lock', 'fv-report-tip-lock'), t('Hardware, settings, timings, errors and the last part of the run log. Prompts, file paths and keys are removed automatically; no images or videos.',
        '包含硬件、设置、耗时、错误信息和末段运行日志。提示词、文件路径和密钥会自动去掉，不含图片和视频。'));
    seen.append(glyph('globe', 'fv-report-tip-lock'), t('Once submitted on GitHub, anyone can see it.', '提交到 GitHub 后，任何人都能看到。'));
    const send = el('button', 'fv-action fv-action-primary'); send.type = 'button';
    const sendText = el('span', null, t('Submit feedback', '前往反馈页面提交'));
    send.append(sendText, glyph('external'));
    send.title = t('Opens the feedback page', '打开反馈页面');
    send.onclick = async () => {
        if (send.disabled) return;
        send.disabled = true; sendText.textContent = t('Preparing…', '正在整理…');
        try { const address = await submit(); closeForGood(); sent(address); }
        catch (error) {
            send.disabled = Boolean(error?.gone);
            sendText.textContent = error?.gone ? t(...REPORT_GONE) : t('Report unavailable · retry', '报告暂不可用 · 重试');
        }
    };
    row.append(send);
    text.append(title, lead, note, seen);
    card.append(mark, text, row, close);
    tip.append(card);
    tip.addEventListener('keydown', event => {
        if (event.key !== 'Escape') return;
        event.preventDefault(); event.stopPropagation(); leave();
    });
    if (mode === 'invite') anchor.classList.add('fv-report-attention');
    bar.after(tip);
    // The notch sits under the Report button's centre.
    const notch = anchor.getBoundingClientRect(), box = card.getBoundingClientRect();
    tip.style.setProperty('--fv-tip-notch', `${Math.max(18, Math.min(box.width - 18, notch.left + notch.width / 2 - box.left))}px`);
    // Open from nothing to the card's own height, so the picture eases up.
    if (animate && !reducedMotion() && typeof tip.animate === 'function') {
        tip.animate([{maxHeight: '0px', paddingTop: '0px', opacity: 0}, {maxHeight: `${tip.offsetHeight}px`, paddingTop: '6px', opacity: 1}],
            {duration: 340, easing: 'cubic-bezier(.22,1,.36,1)'});
    }
    return tip;
}

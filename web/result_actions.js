import { api } from '../../scripts/api.js';
import { outputDownloadURL, checkedDownload, anchoredNotice, unreadableVideoText } from './output_download.js';
import { shareButton } from './share.js';
import { canExtend, extendText, extendSourceProblem, extendSourceState } from './studio_extend.js';
import { issueButton } from './issue_button.js';
import { savedSettings, differs } from './result_reuse.js';
import { filledReceipt, undoable } from './reuse_media.js';
import { REPORT_GONE } from './report_issue.js';
import { listenDialogKey } from './dialog_keys.js';
import { userMessage } from './user_message.js';
import { copyText as copyClipboardText } from './clipboard_text.js';

const css = document.createElement('link');
css.rel = 'stylesheet'; css.href = new URL('./result_actions.css', import.meta.url).href; document.head.append(css);

const ICONS = {
    back: '<path d="M13 8H3m0 0 4-4M3 8l4 4"/>',
    sidebar: '<rect x="2" y="2.5" width="12" height="11" rx="1.5"/><path d="M9.5 2.5v11"/>',
    download: '<path d="M8 2.5v7.5m0 0 3-3m-3 3-3-3M3 11.5v1a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1v-1"/>',
    share: '<path d="M8 10V2.5m0 0L5.2 5.3M8 2.5l2.8 2.8M4.5 7.5H4a1 1 0 0 0-1 1v4a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1v-4a1 1 0 0 0-1-1h-.5"/>',
    report: '<path d="M9.5 2H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h6a1 1 0 0 0 1-1V4.5L9.5 2Z"/><path d="M9.5 2v2.5H12M6.5 8h3M6.5 10.5h3"/>',
    chevron: '<path d="m4.5 6.5 3.5 3 3.5-3"/>',
    extend: '<rect x="1.5" y="4" width="8" height="8" rx="1.5"/><path d="M11.5 8h3m0 0-1.5-1.5M14.5 8 13 9.5"/>',
    lock: '<rect x="3.5" y="7" width="9" height="6.5" rx="1.5"/><path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2"/>',
    close: '<path d="m4 4 8 8M12 4l-8 8"/>',
    expand: '<path d="M9.5 2.5h4v4M13.5 2.5 9 7M6.5 13.5h-4v-4M2.5 13.5 7 9"/>',
    copy: '<rect x="5.5" y="5.5" width="8" height="8" rx="1.5"/><path d="M10.5 5.5v-1a1 1 0 0 0-1-1h-5a1 1 0 0 0-1 1v5a1 1 0 0 0 1 1h1"/>',
    trash: '<path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.6 8.1a1 1 0 0 0 1 .9h3.8a1 1 0 0 0 1-.9l.6-8.1M7 7v4M9 7v4"/>',
    star: '<path d="M8 1.9 9.9 5.8l4.3.6-3.1 3 .8 4.3L8 11.7l-3.9 2 .8-4.3-3.1-3 4.3-.6Z"/>',
    heart: '<path d="M8 13.5 2.6 8.3a3.3 3.3 0 0 1 4.7-4.6L8 4.4l.7-.7a3.3 3.3 0 0 1 4.7 4.6Z"/>',
    reuse: '<path d="M2.8 8a5.2 5.2 0 1 0 1.6-3.8M2.8 2.6v2.8h2.8"/><path d="M8 5.6V8l1.8 1.2"/>',
    upscale: '<circle cx="7" cy="7" r="4.5"/><path d="m10.5 10.5 3 3M7 5v4M5 7h4"/>',
    more: '<circle cx="3.5" cy="8" r=".6"/><circle cx="8" cy="8" r=".6"/><circle cx="12.5" cy="8" r=".6"/>',
};

export function icon(name) {
    const span = document.createElement('span'); span.className = 'fv-icon'; span.setAttribute('aria-hidden', 'true');
    span.innerHTML = `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">${ICONS[name]}</svg>`;
    return span;
}

// Marks a first-pass preview on its picture, with the preview's own size.
export function previewBadge(record, t) {
    const badge = document.createElement('span'); badge.className = 'fv-preview-badge';
    const g = record.preview_geometry;
    badge.textContent = g?.width ? t('First-pass preview · {width} × {height}', '一采预览 · {width} × {height}', { width: g.width, height: g.height })
        : t('First-pass preview', '一采预览');
    return badge;
}

function action(tag, label, name, cls) {
    const e = document.createElement(tag); e.className = 'fv-action ' + cls;
    const text = document.createElement('span'); text.textContent = label;
    if (name) e.append(icon(name));
    e.append(text);
    if (tag === 'button') e.type = 'button';
    return e;
}

// A popover above its button that closes on an outside click or Escape, like a
// native menu. Escape must not also reach the dialog, which would close the window.

// A menu opened from a <details> goes to the top layer (above every other control of the view), placed by its summary:
// above it, aligned to its end edge, or below when there is no room above. The covered controls cannot be reached
// until it closes, and it never sits under a neighbour. Browsers without popovers keep the in-place menu.
export function liftMenu(details, panel, {align = 'end', gap = 8, startAt = null} = {}) {
    if (typeof panel.showPopover !== 'function') return () => {};
    panel.popover = 'manual'; panel.classList.add('fv-lifted');
    const summary = details.querySelector(':scope>summary');
    const place = () => {
        // Measured from the left edge: a fixed panel left where it was would shrink to the room on that side.
        panel.style.left = '0px';
        const r = summary.getBoundingClientRect(), w = panel.offsetWidth, h = panel.offsetHeight;
        // Kept to the end of what opens it; where that would leave the window, to the start of `startAt` (the key it belongs to).
        const from = align === 'end' ? (r.right - w >= 8 || !startAt ? r.right - w : startAt().getBoundingClientRect().left) : r.left;
        const left = Math.max(8, Math.min(from, window.innerWidth - w - 8));
        const top = r.top - h - gap >= 8 ? r.top - h - gap : Math.min(r.bottom + gap, window.innerHeight - h - 8);
        panel.style.left = `${Math.round(left)}px`; panel.style.top = `${Math.round(top)}px`;
    };
    const sync = () => {
        try {
            if (details.open && details.isConnected) { if (!panel.matches(':popover-open')) panel.showPopover(); place(); }
            else if (panel.matches(':popover-open')) panel.hidePopover();
        } catch { /* Not connected yet: the in-place menu shows. */ }
    };
    details.addEventListener('toggle', sync);
    // A menu does not outlive what it was opened from: a new window width or a change of view closes it (otherwise a
    // view shown again would be stacked above it and cover it). A height-only change (a phone's address bar) keeps it.
    const close = () => { if (details.open) details.open = false; };
    let width = window.innerWidth;
    window.addEventListener('resize', () => {
        if (window.innerWidth !== width) { width = window.innerWidth; close(); } else if (details.open) place();
    });
    window.addEventListener('freevideo-view', close); window.addEventListener('freevideo-view-leave', close);
    return sync;
}

function popover(menu, summary, onClose = () => {}) {
    const panel = menu.querySelector(':scope>.fv-menu');
    // A lifted menu places itself when it opens; rows added while it is open call menu.fvPlace() to be placed again.
    if (panel && menu.classList.contains('fv-action-more')) menu.fvPlace = liftMenu(menu, panel);
    const outside = event => { if (menu.open && !menu.contains(event.target)) menu.open = false; };
    menu.addEventListener('toggle', () => {
        if (menu.open) document.addEventListener('pointerdown', outside, true);
        else { document.removeEventListener('pointerdown', outside, true); onClose(); }
    });
    // Escape closes the innermost open menu and gives the focus back to its button. Inside a view the keys are routed
    // by dialog_keys.js, so the handler is registered there as well as on the element (listenDialogKey does both).
    listenDialogKey(menu, 'keydown', event => {
        if (event.key !== 'Escape' || !menu.open) return;
        event.preventDefault(); event.stopPropagation(); menu.open = false; summary.focus({preventScroll: true});
    });
}

// The next step of a first-pass preview. `run` reports its own errors and throws.
export function secondPassAction(t, run) {
    const button = action('button', t('Run second pass', '继续二采'), 'expand', 'fv-action-primary fv-action-second-pass');
    button.dataset.fvTipName = t('Run second pass', '继续二采'); button.dataset.fvTipUse = t('Make the full-size video from this preview', '从这个预览生成全尺寸视频');
    const label = button.lastElementChild;
    let problem;
    button.title = t('Continue from this preview to the full-resolution video.',
        '从这个预览继续生成全分辨率视频。');
    button.onclick = async () => {
        if (button.disabled) return;
        problem?.remove();
        button.disabled = true; button.setAttribute('aria-busy', 'true');
        label.textContent = button.title = t('Adding…', '正在添加…');
        try { await run(); label.textContent = button.title = t('Queued', '已加入队列'); }
        catch (error) {
            button.disabled = false;
            label.textContent = t('Second pass did not start · retry', '二采没有开始 · 重试');
            // The caller has shown the cause; the tooltip and the report carry the error itself.
            const said = error instanceof Error ? `${error.name}: ${error.message}` : String(error ?? '');
            button.title = said ? `${label.textContent}\n${said}` : label.textContent;
            problem = issueButton(t, () => ({where: ['Second pass', '二采'], message: said || label.textContent}));
            button.after(problem);
        } finally { button.removeAttribute('aria-busy'); }
    };
    return button;
}

// Delete asks in a popover first. `remove` throws an Error whose message is shown there.
function deleteAction(t, remove) {
    const menu = document.createElement('details'); menu.className = 'fv-action-menu fv-action-delete';
    const summary = document.createElement('summary'); summary.className = 'fv-action fv-action-secondary';
    const label = document.createElement('span'); label.textContent = t('Delete', '删除');
    summary.append(icon('trash'), label);
    const panel = document.createElement('div'); panel.className = 'fv-menu fv-confirm';
    const title = document.createElement('strong'); title.textContent = t('Delete this creation?', '删除这个作品？');
    const hint = document.createElement('small');
    hint.textContent = t('The video and its files will be deleted.',
        '视频和相关文件都会删除。');
    const problem = document.createElement('small'); problem.className = 'fv-confirm-problem'; problem.hidden = true;
    let problemIssue;
    const row = document.createElement('div'); row.className = 'fv-confirm-actions';
    const cancel = action('button', t('Cancel', '取消'), null, 'fv-action-secondary');
    const confirm = action('button', t('Delete', '删除'), 'trash', 'fv-action-danger');
    cancel.onclick = () => { menu.open = false; summary.focus(); };
    confirm.onclick = async () => {
        problem.hidden = true; problemIssue?.remove();
        confirm.disabled = cancel.disabled = true; confirm.lastElementChild.textContent = t('Deleting…', '正在删除…');
        try { await remove(); menu.open = false; }
        catch (error) {
            problem.textContent = userMessage(error, t, t('Could not delete. Try again.', '未能删除，请重试。')); problem.hidden = false;
            if (error.reportable !== false) {
                problemIssue = issueButton(t, () => ({where: ['Delete creation', '删除作品'], message: error?.message || problem.textContent}));
                problem.after(problemIssue);
            }
        }
        finally { confirm.disabled = cancel.disabled = false; confirm.lastElementChild.textContent = t('Delete', '删除'); }
    };
    row.append(cancel, confirm);
    panel.append(title, hint, problem, row);
    menu.append(summary, panel);
    popover(menu, summary, () => { problem.hidden = true; problemIssue?.remove(); });
    menu.addEventListener('toggle', () => { if (menu.open) cancel.focus(); });
    return menu;
}

// The video cannot be opened: what works on the file (download, extend, share) goes quiet and cannot be used.
export function actionsUnavailable(bar) {
    if (!bar) return;
    bar.dataset.unavailable = 'true';
    for (const item of bar.querySelectorAll('a.fv-action[download], .fv-action-extend, .fv-share-trigger')) {
        item.setAttribute('aria-disabled', 'true'); item.tabIndex = -1;
        if (item.tagName === 'A') item.removeAttribute('href'); else item.disabled = true;
    }
}

// The clipboard copy lives in clipboard_text.js so light modules can use it; callers that import it from here keep working.
export const copyText = text => copyClipboardText(text);

// Fills the prompt, media, size and duration of an earlier video back into the panel. It is offered only when
// the video kept its prompt and the panel does not already hold the same settings. Resolves to the button or null.
// The receipt also names media that was not filled back because its file is gone.
// `reuse`: {now(saved), apply(saved), onEdit(listener) -> stop, receipt?(text, undo, quoted) -> {close()} | false}
async function reuseAction(record, t, reuse) {
    const saved = await savedSettings(api, record);
    if (!saved) return null;
    const label = t('Reuse settings', '复用设置'), said = filledReceipt(saved.media?.missing ?? [], t), filled = said.text, undoLabel = t('Undo', '撤销');
    const make = (...parts) => {
        const text = document.createElement('span'); text.className = 'fv-reuse-text';
        const inner = document.createElement('span'); inner.append(...parts); text.append(inner);
        return text;
    };
    let timer = 0, stop = () => {}, current = null, quit = () => {};
    const offered = () => differs(saved, reuse.now(saved));
    const idle = () => {
        clearTimeout(timer); stop();
        const button = action('button', '', 'reuse', 'fv-action-secondary fv-action-reuse');
        button.dataset.tourId = 'library-reuse';
        button.dataset.fvTipName = label; button.dataset.fvTipUse = t('Bring back its prompt, media, size and length', '带回这条的提示词、素材、尺寸和时长');
        button.lastElementChild.replaceWith(make(label));
        button.hidden = !offered();
        button.onclick = () => {
            const before = reuse.now(saved), hadContent = undoable(saved, before, differs(saved, before));
            quit();
            reuse.apply(saved);
            // A page with the shared toast reports there (with Undo) and keeps the button; otherwise the bar shows it in place.
            const receipt = reuse.receipt?.(filled, hadContent ? () => { quit(); reuse.apply(before); button.hidden = !offered(); } : null, said.quoted);
            if (receipt) {
                button.hidden = !offered();
                // An edit after the fill takes the notice and its Undo away, as it does in the bar, so Undo never
                // takes back what was typed since.
                if (hadContent) {
                    const off = reuse.onEdit(() => { quit(); receipt.close?.(); });
                    quit = () => { off(); quit = () => {}; };
                }
                return;
            }
            show(hadContent ? before : null);
        };
        stop = reuse.onEdit(() => {
            if (!button.isConnected) { stop(); return; }
            button.hidden = !offered();
        });
        swap(button);
    };
    // A later state takes the place of the button in the bar.
    const swap = next => { if (current?.parentNode) current.replaceWith(next); current = next; };
    const show = before => {
        clearTimeout(timer); stop();
        const chip = document.createElement('span'); chip.className = 'fv-action fv-action-secondary fv-action-reuse fv-reuse-done';
        chip.setAttribute('role', 'status');
        chip.append(icon('reuse'));
        const parts = [before ? `${filled} · ` : filled];
        if (before) {
            const undo = document.createElement('button'); undo.type = 'button'; undo.className = 'fv-reuse-undo'; undo.textContent = undoLabel;
            undo.onclick = () => { reuse.apply(before); idle(); };
            parts.push(undo);
        }
        chip.append(make(...parts)); swap(chip);
        timer = setTimeout(idle, before ? 10000 : 1800);
        if (before) stop = reuse.onEdit(() => { if (!chip.isConnected) stop(); else idle(); });
    };
    idle();
    return current;
}

// Download the video first; share and the report follow. A first-pass preview
// leads with `secondPass` instead, and saved creations end with `remove`.
// `diagnostic` downloads the redacted report (and may offer to send it); a
// result without one shows no report entry, because the full generation
// record keeps local paths and is not meant to be shared.
// layout 'stage' (the creative panel): one primary action, the next steps as quiet buttons, and the rest
// (copy path, delete) under More, so the row reads in order of importance.
function moreMenu(t, items) {
    const menu = document.createElement('details'); menu.className = 'fv-action-menu fv-action-more';
    const summary = document.createElement('summary'); summary.className = 'fv-action fv-action-quiet fv-action-icon';
    summary.append(icon('more'));
    const label = t('More', '更多'); summary.setAttribute('aria-label', label);
    summary.dataset.fvTipName = label; summary.dataset.fvTipUse = t('Copy the path, and other actions', '复制路径等其他操作');
    summary.title = `${label} · ${summary.dataset.fvTipUse}`;
    const panel = document.createElement('div'); panel.className = 'fv-menu fv-more-menu'; panel.setAttribute('role', 'menu');
    for (const item of items) { item.classList.add('fv-more-item'); panel.append(item); }
    menu.append(summary, panel);
    popover(menu, summary);
    return menu;
}

// When the bar under the picture has no room left (the work's name beside it is already as short as it gets), the
// report key goes into More, as an item with the same words; it comes back when there is room again (never an
// icon alone). Room is measured, not set by a width: on a wide window the bar no longer fits beside the name and would
// drop to a line of its own; on a phone, where the keys have their own rows, the report key would start a row alone.
function fitReport(bar, report, menu) {
    const panel = menu.querySelector('.fv-more-menu');
    const home = () => { if (report.parentElement !== bar) { report.classList.remove('fv-more-item'); report.removeAttribute('role'); bar.insertBefore(report, menu); } };
    const away = () => { report.classList.add('fv-more-item'); report.setAttribute('role', 'menuitem'); panel.prepend(report); };
    const fits = () => {
        const row = bar.closest('.fvs-stagebar');
        if (!row) return true;
        if (getComputedStyle(bar).flexWrap !== 'wrap') {
            const start = row.firstElementChild;
            if (start && start !== bar && bar.getBoundingClientRect().top >= start.getBoundingClientRect().bottom - 1) return false;
            if (bar.getBoundingClientRect().right > row.getBoundingClientRect().right + 1) return false;
            // The work's name gets its shortest width first (6 em, or all of it when it is shorter): below that there is no room.
            const name = row.querySelector('.fvs-summary-name');
            if (name && name.textContent.trim()) {
                const least = Math.min(parseFloat(getComputedStyle(name).fontSize) * 6, name.scrollWidth);
                if (name.getBoundingClientRect().width + 1 < least) return false;
            }
            return true;
        }
        // On a phone the keys after Download share one row: the report key fits only if all of them, More included,
        // stay on the row it starts on.
        const row2 = [...bar.children].filter(key => !key.classList.contains('fv-action-primary') && key.checkVisibility?.() !== false);
        const top = report.getBoundingClientRect().top;
        return row2.every(key => Math.abs(key.getBoundingClientRect().top - top) < 2);
    };
    const place = () => {
        if (!bar.isConnected) return;
        home();
        if (!fits()) away();
        // More holds nothing else: it shows only while the report key is in it.
        menu.hidden = !panel.childElementCount;
    };
    menu.hidden = !panel.childElementCount;
    if (typeof ResizeObserver !== 'function') return;
    let frame = 0;
    const watch = new ResizeObserver(() => { cancelAnimationFrame(frame); frame = requestAnimationFrame(place); });
    const attach = () => {
        const row = bar.closest('.fvs-stagebar');
        if (!row) return;
        // The row keeps its width while what is beside the bar grows or shrinks: watch those as well.
        for (const part of [row, row.firstElementChild, row.querySelector('.fvs-summary-name'), bar]) if (part) watch.observe(part);
        place();
        document.fonts?.ready.then(() => { if (bar.isConnected) place(); });
    };
    // The bar is built before it is placed on the page.
    queueMicrotask(attach);
}

export function resultActions(record, t, {diagnostic = null, secondPass = null, remove = null, extend = null, reuse = null, favorite = null, layout = '', more = []} = {}) {
    const bar = document.createElement('div'); bar.className = 'fv-actions';
    const stage = layout === 'stage';
    if (stage) bar.dataset.layout = 'stage';
    let download = null, copy = null, favoriteButton = null;
    if (secondPass) bar.append(secondPassAction(t, secondPass));
    if (favorite) {
        const button = action('button', '', stage ? 'star' : 'heart', 'fv-action-secondary fv-action-favorite');
        const sync = () => {
            button.setAttribute('aria-pressed', String(!!record.favorite));
            if (stage) {
                // Under the picture the key names the state ("Favourite" / "Favourited"), after Download; its hover card says what a press does.
                button.lastElementChild.textContent = record.favorite ? t('Favorited', '已收藏') : t('Favorite', '收藏');
                button.dataset.fvTipName = record.favorite ? t('Favorited', '已收藏') : t('Favorite', '收藏');
                button.dataset.fvTipUse = record.favorite ? t('Take this video out of favorites', '把这条视频移出收藏') : t('Keep it at the top of Creations', '在作品里置顶保留');
                button.setAttribute('aria-label', button.lastElementChild.textContent);
                return;
            }
            button.lastElementChild.textContent = button.title = record.favorite
                ? t('Remove from favorites', '取消收藏') : t('Add to favorites', '收藏');
            button.setAttribute('aria-label', button.title);
        };
        sync();
        // The caller reports a failure next to the video; the heart keeps its previous state.
        button.onclick = async () => {
            if (button.disabled) return;
            button.disabled = true; button.setAttribute('aria-busy', 'true');
            const value = !record.favorite;
            try { await favorite(value); record.favorite = value; }
            catch { /* Shown by the caller. */ }
            finally { sync(); button.disabled = false; button.removeAttribute('aria-busy'); }
        };
        favoriteButton = button;
        bar.append(button);
    }
    if (record.video) {
        download = action('a', t('Download video', '下载视频'), 'download', secondPass ? 'fv-action-secondary' : 'fv-action-primary');
        download.href = outputDownloadURL(api, record.video); download.download = '';
        // A file that cannot be read is answered by a line floating over the button, so the bar does not move.
        checkedDownload(api, download, record.video, {missing: () => anchoredNotice(download, unreadableVideoText(t))});
        download.dataset.fvTipName = t('Download video', '下载视频');
        download.dataset.fvTipUse = t('Save the video to this computer', '把视频保存到本机');
        bar.append(download);
        if (stage && favoriteButton) download.after(favoriteButton);
        copy = action('button', t('Copy path', '复制路径'), 'copy', 'fv-action-secondary fv-action-copy');
        copy.dataset.fvTipName = t('Copy path', '复制路径');
        copy.dataset.fvTipUse = t('Copy where the file is saved', '复制视频文件所在位置');
        const text = copy.lastElementChild; let timer = 0;
        // The button keeps the width of its longest label, so the bar does not shift when the label changes.
        text.className = 'fv-copy-text';
        text.dataset.widest = [t('Copy path', '复制路径'), t('Copied', '已复制')].sort((a, b) => b.length - a.length)[0];
        copy.onclick = async () => {
            clearTimeout(timer);
            text.textContent = await copyText(record.video) ? t('Copied', '已复制') : t('Could not copy', '复制失败');
            timer = setTimeout(() => { text.textContent = t('Copy path', '复制路径'); }, 1800);
        };
        bar.append(copy);
        // The creative panel puts Reuse right after the primary action; Copy path goes under More there.
        if (reuse) reuseAction(record, t, reuse).then(button => { if (button && bar.isConnected) (stage ? favoriteButton || download : copy).after(button); });
    }
    if (extend && canExtend(record)) {
        const button = action('button', extendText(t, 'action'), 'extend', 'fv-action-secondary fv-action-extend');
        button.dataset.fvTipName = extendText(t, 'action'); button.dataset.fvTipUse = t('Make the next part from its last frame', '从最后一帧接着生成下一段');
        const label = button.lastElementChild;
        let problem;
        const fault = () => {
            problem?.remove();
            problem = issueButton(t, () => ({where: ['Extend video', '延长视频'], message: label.textContent}));
            button.after(problem);
        };
        // Only a video the server says is gone keeps the issue button; a check that could not finish just retries.
        const available = state => {
            label.textContent = state === 'ok' ? extendText(t, 'action') : `${extendSourceProblem(t, state)} · ${t('retry', '重试')}`;
            button.title = '';
            if (state === 'missing') fault(); else problem?.remove();
            return state === 'ok';
        };
        extendSourceState(api, record).then(available);
        button.onclick = async () => {
            if (button.disabled) return;
            problem?.remove();
            button.disabled = true;
            button.title = t('Checking video…', '正在检查视频…');
            try {
                if (!available(await extendSourceState(api, record))) return;
                if (await extend(record) === null) throw new Error(t('Could not open the editor. Try again.', '无法打开剪辑，请重试。'));
            } catch (error) {
                label.textContent = userMessage(error, t, t('Could not open the editor. Try again.', '无法打开剪辑，请重试。'));
                button.title = label.textContent;
                fault();
            } finally { button.disabled = false; }
        };
        bar.append(button);
    }
    const share = shareButton(record, t);
    share.className = 'fv-action fv-action-secondary fv-share-trigger';
    const label = document.createElement('span'); label.textContent = share.textContent;
    share.replaceChildren(icon('share'), label);
    share.dataset.fvTipName = label.textContent; share.dataset.fvTipUse = t('Export a video or image to send', '导出可发送的视频或图片');
    bar.append(share);
    if (diagnostic) {
        const reportLabel = t('Download report', '下载报告');
        const report = action('button', reportLabel, 'report', 'fv-action-secondary fv-action-report');
        report.dataset.fvTipName = reportLabel; report.dataset.fvTipUse = t('Hardware, settings, timings, errors and logs, to send us', '硬件、设置、耗时、错误和日志，可发给我们');
        // Written out in every layout: replies to reports send people to it by this name, so it is never an icon alone.
        const text = report.lastElementChild;
        let problem;
        report.onclick = async () => {
            if (report.disabled) return;
            problem?.remove();
            report.disabled = true; text.textContent = t('Preparing…', '正在整理…'); report.dataset.state = 'busy';
            let gone = false;
            try { await diagnostic(); text.textContent = reportLabel; delete report.dataset.state; }
            catch (error) {
                gone = Boolean(error?.gone); report.dataset.state = 'error';
                text.textContent = gone ? t(...REPORT_GONE) : t('Report unavailable · retry', '报告暂不可用 · 重试');
                if (!gone) {
                    problem = issueButton(t, () => ({where: ['Diagnostic report', '诊断报告'], message: text.textContent}));
                    report.after(problem);
                }
            }
            finally { report.disabled = gone; }
        };
        // In a video's details it follows Download video, as in the viewer of Creations; under the video in Create the
        // keys keep their order and the report key closes the row.
        if (!stage && download?.parentElement === bar) download.after(report); else bar.append(report);
    }
    if (remove) bar.append(deleteAction(t, remove));
    if (stage) {
        const rest = [copy, ...more].filter(Boolean);
        const reportKey = bar.querySelector('.fv-action-report');
        if (rest.length || reportKey) {
            const menu = moreMenu(t, rest);
            bar.append(menu);
            if (reportKey) fitReport(bar, reportKey, menu);
        }
    }
    return bar;
}

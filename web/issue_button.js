// The "Report a problem" button that sits beside a failure message: one component for every place that
// shows one. A click opens the GitHub feedback form with the error sentence already in it; the report
// and typed text never travel (the message goes through the same redaction as the failure card's report).
import {createErrorReport} from './error_panel.js';
import {REPORT_ASK, reportAskElement, reportAskLine} from './report_ask.js';
export {REPORT_ASK, reportAskElement, reportAskLine};
import {focusReportTip, reportIssue, showReportTip} from './report_issue.js';
import { translatorFor, plainText } from './i18n.js';

const MESSAGE = 300, TAIL = 1500;
const ISSUE_FORM = 'https://github.com/FlashML-org/FreeVideo/issues/new';

/**
 * Title, text and summary for the prefilled form. `where` is [English, Chinese] words for the place
 * ("Export", "导出"); `message` is the sentence the user sees; `facts` is an optional flat object of numbers,
 * states and fixed code identifiers (never user text or paths) that travels in the summary.
 */
export function issueDraft({where, message, kind = null, facts = null}, t = translatorFor(null, false)) {
    const place = Array.isArray(where) ? where : [String(where || 'FreeVideo'), String(where || 'FreeVideo')];
    // A report carries plain text: the marks that hold names on one line on screen stay on the screen.
    const clean = createErrorReport({exception_message: plainText(message || '')}).message;
    const lines = clean.split(/\r?\n/).filter(line => line.trim());
    // A traceback ends with the line that names the error; any other message starts with it.
    const first = (/^Traceback/.test(lines[0] || '') ? lines[lines.length - 1] : lines[0]) || '';
    const text = [t('FreeVideo showed an error.', 'FreeVideo 显示了一个错误。'),
        `Where: ${place[0]}`, `Error: ${first.trim().slice(0, MESSAGE)}`, ...(kind ? [`Kind: ${kind}`] : [])].join('\n');
    const tail = clean.length <= TAIL ? clean : clean.slice(0, 500) + '\n...\n' + clean.slice(-(TAIL - 505));
    return {title: plainText(`[Feedback] ${t(place[0], place[1])}`), text: plainText(text), summary: JSON.stringify(facts && Object.keys(facts).length ? {where: place[0], kind, tail, facts} : {where: place[0], kind, tail})};
}

// Browser-only modules, loaded as the button appears so the click opens the page at once
// (a page opened after waiting can be blocked as a pop-up).
let modules = null;
const load = () => modules || (modules = Promise.all([import('./feedback.js'), import('./updates.js')])
    .then(([feedback, updates]) => ({feedback, updates})).catch(() => null));

// The same report opened again within this long is a repeated click: one form is enough (a burst of clicks once opened
// eight identical forms in eleven seconds). A different report opens at once.
export const REPEAT_MS = 10000;
let lastOpened = {key: '', at: -Infinity, url: ''};
// The address of the form opened last: the way to it again when a click within REPEAT_MS opened nothing.
export const lastIssueURL = () => lastOpened.url;
// Forgets the form opened last, so the next click opens one whatever it reports (checks that open the same report in
// separate cases, on a clock that does not move, start each case from here).
export const forgetOpened = () => { lastOpened = {key: '', at: -Infinity, url: ''}; };
// Opens the prefilled form for `value` ({where, message, kind, facts}); also used by a notice's "Report a problem".
// Returns false when it was the same report again within REPEAT_MS, so nothing opened.
export async function openIssue(t, value, open = (url, features) => globalThis.open?.(url, '_blank', features), now = () => Date.now()) {
    const draft = issueDraft(value, t);
    const key = draft.title + '\n' + draft.text, at = now();
    if (key === lastOpened.key && at - lastOpened.at < REPEAT_MS) return false;
    lastOpened = {key, at, url: ''};
    const ready = await load();
    // Modules that did not load still leave the blank form reachable.
    const url = ready ? ready.feedback.feedbackIssueURL(draft.text, ready.updates.productVersion(), draft.summary, draft.title)
        : `${ISSUE_FORM}?${new URLSearchParams({template: 'feedback.yml', title: draft.title, feedback: draft.text})}`;
    lastOpened.url = url;
    open(url, 'noopener');
    return true;
}
// Starts loading the form's modules ahead of a click.
export const preloadIssue = () => { load(); };

function icon() {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 16 16'); svg.setAttribute('aria-hidden', 'true'); svg.setAttribute('focusable', 'false');
    const path = document.createElementNS(svg.namespaceURI, 'path');
    path.setAttribute('d', 'M13.5 2.5h-11a1 1 0 0 0-1 1v7a1 1 0 0 0 1 1h2v3l3.5-3h5.5a1 1 0 0 0 1-1v-7a1 1 0 0 0-1-1Z');
    svg.append(path);
    return svg;
}

let sheet = null;
// Also used by a plain secondary button that sits beside this one (a note's "Open settings").
export function style() {
    if (sheet?.parentNode) return;
    sheet = document.createElement('style'); sheet.id = 'freevideo-issue-button-style';
    sheet.textContent = `.fv-issue-button{display:inline-flex;align-items:center;gap:6px;min-height:var(--fv-h-sm,32px);box-sizing:border-box;border:1px solid var(--fv-border,#45454a);border-radius:var(--fv-r-sm,8px);background:transparent;color:var(--fv-muted,#bbb);padding:4px 11px;font:inherit;font-size:13px;cursor:pointer}
.fv-issue-button:hover{color:var(--fv-ink,#eee);border-color:var(--fv-ink,#eee)}.fv-issue-button svg{width:14px;height:14px;fill:none;stroke:currentColor;stroke-width:1.5;stroke-linejoin:round}
.fv-issue-button[hidden]{display:none!important}
.fv-issue-again,.fv-issue-ask{display:block;margin-top:6px;font-size:12px;color:var(--fv-muted,#bbb)}.fv-issue-ask-wrap{display:contents}.fv-issue-ask-wrap[hidden]{display:none!important}.fv-issue-again:hover{color:var(--fv-ink,#eee)}`;
    document.head.append(sheet);
}

/**
 * The button. `source` is {where, message, kind} or a function returning it when clicked (null: nothing to send).
 * `route` ({has, download, fetch, version}) is a run's diagnostic report: while it exists the click saves it and
 * the report tip opens the form, instead of the feedback form.
 */
export function issueButton(t, source, {className = '', route = null, open = (url, features) => globalThis.open?.(url, '_blank', features)} = {}) {
    style();
    const button = document.createElement('button'); button.type = 'button';
    button.className = `fv-issue-button ${className}`.trim();
    const label = t('Report a problem', '提交问题');
    // The label says "Opened" for a while after the form opened, and says it politely to a screen reader too.
    const text = document.createElement('span'); text.textContent = label; text.setAttribute('aria-live', 'polite');
    button.append(icon(), text);
    load();
    // Opened: the key says so for REPEAT_MS and stays usable. A click in that time opens no second form (it is most
    // likely "did it open?"); the line under the key offers the same form again, and only clicking it opens one.
    let again = null, resetTimer = 0;
    const reset = () => { clearTimeout(resetTimer); text.textContent = label; again?.remove(); again = null; };
    button.onclick = async () => {
        const value = typeof source === 'function' ? source() : source;
        if (!value) return;
        if (route?.has()) {
            // Inside issueWithAsk the line holding the button is the wrapper's parent.
            const bar = button.parentElement?.classList.contains('fv-issue-ask-wrap') ? button.parentElement.parentElement : button.parentElement;
            if (focusReportTip(bar)) return;
            try { await route.download(); } catch { return; }
            showReportTip(bar, button, t, {mode: 'downloaded', submit: () => reportIssue(route.fetch, route.version(), {save: false})});
            return;
        }
        if (await openIssue(t, value, open)) {
            reset(); text.textContent = t('Opened', '已打开');
            resetTimer = setTimeout(reset, REPEAT_MS);
        } else if (!again && lastIssueURL()) {
            again = document.createElement('a'); again.className = 'fv-issue-again';
            again.textContent = t("Page didn't open? Open the feedback page", '页面没有打开？点此前往反馈页面');
            again.href = lastIssueURL(); again.target = '_blank'; again.rel = 'noopener';
            button.after(again);
        }
    };
    return button;
}

/**
 * The button beside a failure, with the line every failure message ends with ("Send us the report…") just before it.
 * Same arguments as issueButton. The wrapper takes no box of its own (display: contents), so the line and the button sit
 * where the button alone would; hiding or removing the wrapper hides or removes both. `wrapper.button` is the button.
 */
export function issueWithAsk(t, source, options = {}) {
    const button = issueButton(t, source, options);
    const wrapper = document.createElement('span'); wrapper.className = 'fv-issue-ask-wrap';
    wrapper.append(reportAskElement(t, 'span'), button);
    wrapper.button = button;
    // Hidden or shown as one: the button follows the wrapper, so code that reads the button's own `hidden` stays right.
    Object.defineProperty(wrapper, 'hidden', {configurable: true, get: () => button.hidden,
        set: value => { button.hidden = Boolean(value); wrapper.toggleAttribute?.('hidden', Boolean(value)); }});
    return wrapper;
}

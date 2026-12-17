// The line every failure message ends with, beside its "Report a problem" (CEO wording, one place for every view).
// A module of its own with no imports, so the phone page (which loads only what the access proxy serves) can use it too.
export const REPORT_ASK = ["Send us the report and we'll tune FreeVideo for your device.", '把报告发给我们，我们会针对你的设备专门优化。'];
export const reportAskLine = t => t(...REPORT_ASK);
// The line as a muted element of its own (`tag`: 'p' in a card, 'span' inside a line of text); class fv-issue-ask.
export function reportAskElement(t, tag = 'p') {
    const line = document.createElement(tag); line.className = 'fv-issue-ask'; line.textContent = reportAskLine(t);
    return line;
}
// The feedback form with a short draft already in it, for a page that cannot load the full "Report a problem" button
// (the phone page). `message` is the sentence the page showed (FreeVideo's own words, never a path or typed text).
export const ISSUE_FORM = 'https://github.com/FlashML-org/FreeVideo/issues/new';
export function feedbackFormURL({where, message}) {
    const place = Array.isArray(where) ? where[0] : String(where || 'FreeVideo');
    const first = String(message || '').split(/\r?\n/).find(line => line.trim()) || '';
    return `${ISSUE_FORM}?${new URLSearchParams({template: 'feedback.yml', title: `[Feedback] ${place}`,
        feedback: ['FreeVideo showed an error.', `Where: ${place}`, `Error: ${first.trim().slice(0, 300)}`].join('\n')})}`;
}

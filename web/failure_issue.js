// What a failure card sends to GitHub: the redacted report's summary, never the report file,
// paths or typed text (the report was already cleaned). feedback.js turns it into the address.
import { translatorFor } from './i18n.js';
const PHASES = [
    [/download|dependenc/i, ['downloading files', '下载文件']],
    [/load/i, ['loading the model', '模型加载']],
    [/prompt|text|encod|reference/i, ['encoding', '编码']],
    [/sampl|denois|first|second|refine|pass|step/i, ['sampling', '采样']],
    [/decod|vae/i, ['decoding', '解码']],
    [/save|mux|output|write/i, ['saving the video', '保存视频']],
];

/** The stage a generation stopped in, as [English, Chinese] words, or null when the report does not say. */
export function failureStage(report) {
    if (report?.stage === 'submission') return ['submitting the task', '提交任务'];
    if (report?.stage === 'queue') return ['queue operation', '队列操作'];
    // A resource-planning snapshot label says where the resources were last read, not where the run stopped.
    const named = [report?.progress?.phase, report?.progress?.stage,
        /^Stage: (\S+)/m.exec(String(report?.details || ''))?.[1]]
        .filter(name => name && !/^(?:before|after)-encoding$|^retry-\d+$/.test(name));
    for (const name of named)
        for (const [pattern, words] of PHASES) if (pattern.test(name)) return words;
    return null;
}

// The names someone gave (a character, a canvas, an edit, words of a prompt) stand in quotation marks in the sentences the
// page and the engine say. The form is public, so what stands in them is left out of it.
const CLOSES = {'“': '”', '„': '“”', '‘': '’', '‚': '‘’', '«': '»', '‹': '›', '「': '」', '『': '』', '《': '》', '"': '"', "'": "'"};
// A letter or a digit beside a straight mark makes it an apostrophe or the other end; Chinese is written with no space there.
const WORD = /[\p{L}\p{N}\p{M}_]/u, UNSPACED = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}\p{Script=Thai}]/u;
const inWord = char => char !== undefined && WORD.test(char) && !UNSPACED.test(char);
// What the redaction wrote in a name's place, a source file of a traceback, and Python's own words for a name of the code.
const REMOVED = /^<(?:[A-Z]+ REMOVED|LoRA file|FILE|PATH|REDACTED)>$/, SOURCE = /^[^"]*\.py$|^<[a-z][\w .]*>$/;
const CODE_BEFORE = /(?:No module named|has no attribute|unexpected keyword argument|cannot import name) $/, CODE_AFTER = /^ object (?:has no attribute|is not|does not support|cannot be)\b/;

function kept(inside, mark, before, after) {
    if (REMOVED.test(inside) || mark === '"' && /\bFile $/.test(before) && SOURCE.test(inside)) return true;
    return mark === "'" && /^[\w.]+$/.test(inside) && (CODE_BEFORE.test(before) || CODE_AFTER.test(after));
}

/** The text with what stands in quotation marks replaced by "…". A mark that is never closed (a sentence cut short) hides the
 *  rest of the text; a single straight one, which can be an apostrophe, the rest of its line. */
export function withoutQuoted(value) {
    const text = String(value ?? ''), chars = Array.from(text);
    let out = '', last = null, loose = false;  // last: the pair left out before on this line; loose: a ' was not closed
    for (let at = 0; at < chars.length; at++) {
        const mark = chars[at], closes = CLOSES[mark], straight = closes === mark;
        if (mark === '\n') last = null;
        // The other end of a pair already closed: the name held a mark of its own, and this is where it ends.
        if (last?.closes.includes(mark) && !inWord(chars[at + 1]) && (!straight || inWord(chars[at - 1]))) {
            out = out.slice(0, last.end) + mark;
            continue;
        }
        // After a letter a ' is an apostrophe; a " is one of a pair there too (LoRA"name"), and inches only after a number.
        if (!closes || straight && inWord(chars[at - 1]) && (mark === "'" || /\p{N}/u.test(chars[at - 1]))) { out += mark; continue; }
        let depth = 1, end = at + 1;
        // After one ' without its other end the rest is not looked through again for each of them.
        for (; end < chars.length && !(loose && mark === "'"); end++) {
            const char = chars[end], ends = closes.includes(char) && (!straight && !'’‘'.includes(char) || !inWord(chars[end + 1]));
            if (ends) { if (!--depth) break; } else if (char === mark && !(straight && inWord(chars[end - 1]))) depth++;
        }
        if (depth) {  // never closed
            const line = mark === "'" ? chars.indexOf('\n', at) : -1;
            loose ||= mark === "'";
            out += mark + '…';
            if (line < 0) return out;
            at = line - 1;
            continue;
        }
        const inside = chars.slice(at + 1, end).join('');
        if (kept(inside, mark, out.slice(-40), chars.slice(end + 1, end + 40).join(''))) out += mark + inside + chars[end];
        else {
            out += mark + (inside.trim() ? '…' : inside);
            last = {closes, end: out.length};
            out += chars[end];
        }
        at = end;
    }
    return out;
}

const TAIL = 1500, TAIL_HEAD = 500;
// The engine's one-line summary of a Mac run (machine, size, length, settings, retry). It travels as its
// own field, so a long traceback cannot cut it and it does not take room from the tail.
const RUN_LINE = /^Run: .*(?:\r?\n|$)/m;

// The engine's failure text, not ComfyUI's traceback after it: details end with
// the bridge's own frames. The error and stage lead that text and the child
// log's error ends it, so a long one gives up its middle.
function failureText(report) {
    const message = String(report?.message || '');
    return message.includes('\n') ? message : String(report?.details || '');
}

function cause(report) {
    const text = failureText(report).replace(RUN_LINE, '');
    if (text.length <= TAIL) return text;
    return text.slice(0, TAIL_HEAD) + '\n...\n' + text.slice(-(TAIL - TAIL_HEAD - 5));
}

/** Title, text and summary for the prefilled issue. `lora` marks a LoRA the check judged wrongly; `engineExit` is the
 *  record of the engine's last unexpected stop, when the launcher saw one. */
export function failureIssue(report, kind, {lora = false, t = translatorFor(null, false), engineExit = null, loopStalls = []} = {}) {
    const stage = failureStage(report);
    const lines = String(report?.message || '').split(/\r?\n/).filter(line => line.trim());
    // A traceback ends with the line that names the error; any other message starts with it.
    const first = (/^Traceback/.test(lines[0] || '') ? lines[lines.length - 1] : lines[0]) || '';
    const text = [lora ? 'FreeVideo refused this LoRA. The verdict is reported as a misjudgment.' : 'FreeVideo reported a generation failure.',
        `Stage: ${stage ? stage[0] : report?.stage || 'unknown'}`, `Error: ${first.trim().slice(0, 300)}`,
        `Kind: ${kind || 'unknown'}`].join('\n');
    const types = (report?.nodes || []).map(node => node.type).filter(Boolean);
    const run = RUN_LINE.exec(failureText(report))?.[0].trim().slice(5, 505);
    const summary = JSON.stringify({kind: kind || 'unknown', stage: report?.stage, exception_type: report?.exception_type,
        known_error: report?.known_error, nodes: types, settings: report?.settings, progress: report?.progress,
        // Before the long tail: an over-long summary is cut from its end.
        engine_exit: engineExit || undefined, loop_stalls: loopStalls?.length ? loopStalls : undefined, connection: report?.connection, frontend_version: report?.frontend_version, run, tail: cause(report)});
    const title = lora ? t('[Feedback] LoRA compatibility misjudged', '[Feedback] LoRA 兼容判断有误')
        : t('[Feedback] Generation did not finish', '[Feedback] 生成未完成') + (stage ? t(`: ${stage[0]}`, `：${stage[1]}`) : '');
    return {title, text, summary};
}

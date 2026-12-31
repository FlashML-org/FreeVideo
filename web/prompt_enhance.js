import {isNetworkTypeError, connectionLostText, detectBrowserExtension, browserExtensionAdvice} from './browser_extension.js';
import {parse as parseTimed} from './timed_prompt.js';
import {keepShortWordsIn} from './i18n.js';
import {headed} from './prompt_sections.js';

// Words that ask a person to say something particular. Talk and chat are left out: people chatting in a cafe is
// background voices, where unclear speech is what was asked for.
const SPEECH_WORDS = /\b(?:says|said|saying|speaks|speaking|tells|asks|replies|narrates)\b|说话|说道|讲话|解说|旁白/i;
// A clause that says no one speaks ("never speaks", "says nothing", "不说话", "无旁白") asks for the opposite; any
// negation in the clause is enough to leave it out (a missed hint costs less than a wrong one).
const NEGATION = /\b(?:no|not|never|nothing|nobody|none|without|neither|nor)\b|n['’]t\b|不|没|無|无|别|別|未|勿/i;
const CLAUSES = /[.!?;,:\n。！？；，：、]+/;
// The words themselves: anything in a pair of quotation marks (the marks freevideo_engine/prompt_vlm/rules.py reads as
// spoken lines, and single ones), H3's own <d>…</d>, or a timed line "0:02 Name: words".
const QUOTED_WORDS = /"[^"\n]+"|“[^”\n]+”|「[^」\n]+」|『[^』\n]+』|＂[^＂\n]+＂|«[^»\n]+»|„[^“”\n]+[“”]|»[^«\n]+«|‘[^’\n]+’|(?<![\p{L}\p{N}])'[^'\n]+'(?![\p{L}\p{N}])|<d>[\s\S]*?<\/d>/u;

/** True when the prompt asks someone to speak but gives none of the words: H3 then makes a voice that says no real words. */
export function speechWithoutWords(text) {
    if (typeof text !== 'string' || QUOTED_WORDS.test(text)) return false;
    if (!text.split(CLAUSES).some(clause => SPEECH_WORDS.test(clause) && !NEGATION.test(clause))) return false;
    try { return !parseTimed(text)[1].some(row => row.kind === 'speech'); } catch { return false; }
}
// The line waits this long after the last key, so it never flickers while a sentence is being typed.
export const WORDS_CHECK_MS = 1000;

// Original and enhanced prompts are separate workflow drafts, never diagnostics.
export class PromptVersions {
    constructor(saved, text) {
        this.value = saved && typeof saved.original === 'string' && typeof saved.rewritten === 'string'
            ? {...saved} : {enabled: false, original: text, rewritten: '', selected: 'original', context: ''};
        if (!['original', 'rewritten'].includes(this.value.selected)) this.value.selected = 'original';
        if (this.text() !== text) this.edit(text);
    }
    text() { return this.value[this.value.selected]; }
    // Clearing or replacing all of the enhanced text starts a new scene rather than
    // a tweak of the rewrite, so a later rewrite starts from it, not the old original.
    edit(text, restart = false) {
        this.value.edits = (this.value.edits || 0) + 1;
        if (restart && this.value.selected === 'rewritten') {
            Object.assign(this.value, {original: text, originalModel: '', rewritten: '', model: '', selected: 'original', context: '', useOriginal: false});
            return;
        }
        this.value[this.value.selected] = text;
        const form = this.value.selected === 'rewritten' ? 'model' : 'originalModel';
        if (headed(this.value[form])) this.value[form] = '';
        if (this.value.selected === 'original') { this.value.context = ''; if (restart) this.value.originalModel = ''; }
    }
    // Text put in the box from elsewhere starts a new scene. `model` is the H3 text it shows in short, sent as written
    // until the box is cleared or replaced.
    adopt(text, model = '') {
        // A version saved in sections before the box showed it in short (an older workflow) keeps its place.
        if (model && model !== text && model === this.text()) {
            this.value[this.value.selected] = text;
            this.value[this.value.selected === 'rewritten' ? 'model' : 'originalModel'] = model;
            return;
        }
        this.edit(text, true);
        this.value.originalModel = model === text ? '' : model;
    }
    key(context) { return JSON.stringify({text: this.value.original, ...context}); }
    // `model` is the rewrite as the model wrote it, kept when the box shows it in a shorter form.
    accept(key, context, text, model = text) {
        if (this.key(context) !== key || !this.value.enabled || this.value.useOriginal) return false;
        this.value.rewritten = text; this.value.model = model === text ? '' : model;
        this.value.selected = 'rewritten'; this.value.context = key;
        return true;
    }
    fresh(context) { return Boolean(this.value.rewritten && this.value.context === this.key(context)); }
    select(name) { if (name === 'original' || this.value.rewritten) { this.value.selected = name; this.value.useOriginal = name === 'original'; } }
}

// Best-effort imports have no UI state and never hold up enhancement or video.
// onState receives the server's prestart state ({phase: starting, importing, ready, ...}) after each request.
export function promptPrestart(api, nodeId, enabled, alive = () => true, onState = () => {}) {
    let pending = null, completed = false;
    // Enhancement can be turned off, or the panel closed, while the token is fetched.
    const ready = () => alive() && enabled();
    function request() {
        if (!ready()) return Promise.resolve();
        if (pending) return pending;
        pending = (async () => {
            const reply = await api.fetchApi('/freevideo/prompt-vlm');
            if (!reply.ok || !ready()) return;
            const info = await reply.json();
            if (!ready()) return;
            const started = await api.fetchApi('/freevideo/prompt-vlm/prestart', {method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-FreeVideo-Prompt': info.token}, body: '{}'});
            if (started?.ok) onState((await started.json())?.state || null);
        })().catch(() => {}).finally(() => { pending = null; });
        return pending;
    }
    const onExecuted = event => { if (String(event.detail?.node) === String(nodeId)) completed = true; };
    const onStatus = event => {
        const remaining = (event.detail?.status || event.detail)?.exec_info?.queue_remaining;
        if (completed && remaining === 0) {
            completed = false;
            if (enabled()) void request();
        }
    };
    api.addEventListener('executed', onExecuted);
    api.addEventListener('status', onStatus);
    return {request, dispose() {
        api.removeEventListener('executed', onExecuted);
        api.removeEventListener('status', onStatus);
    }};
}

// The longest prompt the rewrite service accepts (freevideo_engine/prompt_vlm/rules.py).
const PROMPT_LIMIT = 12000;

// An empty box is never rewritten, the untouched starter prompt included:
// enhancement waits for the user's own scene.
// `prepare` turns the user's text into what the model reads (character mentions written out with their pictures);
// `restore` turns the rewrite back into the user's terms (the mentions written as the user wrote them), and `display`
// into what the box shows; the restored rewrite is kept for the request (see prompt_sections.js).
// Why a rewrite cannot start now, from what the page already knows of its queue; '' when nothing is known to run.
// One set of sentences for the Rewrite key and the key that writes a prompt from media. The size, length and time are
// written as the queue list writes them; a number keeps to its unit on one line (no-break spaces added here, not in the
// language files).
const KEEP = text => String(text).replaceAll(' ', '\u00a0');
const sizeText = (width, height) => KEEP(`${width} × ${height}`);
export function queueBusyWhy(t, state, remainingSeconds = null, line = false) {
    // The page's own tasks, and the ones of other windows or nodes in the same queue (counted only).
    const others = Number.isInteger(state?.others) && state.others > 0 ? state.others : 0;
    if (!state?.running && !state?.pending?.length && !others) return '';
    const g = state.running?.inputs, more = (state.pending?.length || 0) + others;
    const known = state.running && Number.isFinite(g?.width) && Number.isFinite(g?.height) && Number(g?.seconds) > 0;
    // The key's card has the key's name as its title; the status line has none, so it says what becomes possible.
    if (!known) return line ? t('Rewriting is available when the current queue finishes.', '当前队列中的任务完成后可以增强。')
        : t('Available when the current queue finishes.', '当前队列中的任务完成后可用。');
    const values = { size: sizeText(g.width, g.height), length: KEEP(t('{seconds} s', '{seconds} 秒', { seconds: g.seconds })), M: more };
    if (more > 0) return line
        ? t('Rewriting is available when the queue finishes: the {size} · {length} video and {M} more.', '正在生成 {size} · {length}的视频，之后还有 {M} 个任务排队，全部完成后可以增强。', values)
        : t('Available when the queue finishes: the {size} · {length} video and {M} more.', '正在生成 {size} · {length}的视频，之后还有 {M} 个任务排队，全部完成后可用。', values);
    if (!(Number.isFinite(remainingSeconds) && remainingSeconds >= 0)) return line
        ? t('Rewriting is available when the {size} · {length} video finishes.', '正在生成 {size} · {length}的视频，完成后可以增强。', values)
        : t('Available when the {size} · {length} video finishes.', '正在生成 {size} · {length}的视频，完成后可用。', values);
    const minutes = remainingSeconds < 60 ? 1 : Math.ceil(remainingSeconds / 60);
    const timed = { ...values, time: KEEP(t('{minutes} min', '{minutes} 分钟', { minutes })) };
    if (remainingSeconds < 60) return line
        ? t('Rewriting is available in less than a minute, when the {size} · {length} video finishes.', '正在生成 {size} · {length}的视频，不到 {time}后可以增强。', timed)
        : t('Available in less than a minute, when the {size} · {length} video finishes.', '正在生成 {size} · {length}的视频，不到 {time}后可用。', timed);
    return line
        ? t('Rewriting is available in about {time}, when the {size} · {length} video finishes.', '正在生成 {size} · {length}的视频，约 {time}后可以增强。', timed)
        : t('Available in about {time}, when the {size} · {length} video finishes.', '正在生成 {size} · {length}的视频，约 {time}后可用。', timed);
}
// The picture page's own generation.
export function imageBusyWhy(t, size, line = false) {
    if (!(Number.isFinite(size?.width) && Number.isFinite(size?.height))) return line
        ? t('Rewriting is available when the current queue finishes.', '当前队列中的任务完成后可以增强。')
        : t('Available when the current queue finishes.', '当前队列中的任务完成后可用。');
    const values = { size: sizeText(size.width, size.height) };
    return line ? t('Rewriting is available when the {size} image finishes.', '正在生成 {size} 的图片，完成后可以增强。', values)
        : t('Available when the {size} image finishes.', '正在生成 {size} 的图片，完成后可用。', values);
}

export function createPromptEnhancer({node, input, editor, api, context, setText, t, starter = '', prepare = text => text, resolve = async scene => scene, restore = text => text, display = text => text, onReport = () => {}, onChange = () => {}, issueButton = null, busyReason = () => '', speech = null}) {
    const saved = node.properties?.freevideo_prompt_versions;
    // Drafts saved before the starter became a placeholder hold it as the original.
    const versions = new PromptVersions(starter && saved?.original === starter ? {...saved, original: ''} : saved, input.value);
    const el = (tag, text, cls) => { const e = document.createElement(tag); if (text) e.textContent = text; if (cls) e.className = cls; return e; };
    const element = el('div', null, 'fv-enhance');
    const bar = el('div', null, 'fv-enhance-bar'), label = el('label', null, 'fv-enhance-toggle');
    const toggle = el('input'); toggle.type = 'checkbox'; toggle.setAttribute('role', 'switch'); toggle.disabled = input.disabled;
    toggle.setAttribute('aria-label', t('Prompt enhancement', '提示词增强'));
    label.append(toggle, el('span', t('Prompt enhancement', '提示词增强')));
    // Product words on screen: what it does, not what it is built on.
    label.dataset.fvTipName = t('Prompt enhancement', '提示词增强');
    label.dataset.fvTipUse = t('Rewrite the prompt in more detail first, on this computer', '生成前在本机把提示词写得更具体');
    label.title = t('Rewrites the prompt in more detail before generating, on this computer, using your reference images.', '生成前在本机结合参考图，把提示词写得更具体。');
    const enhancementHint = label.title;
    // The compact form for a tool row: one key, lit while enhancement is on. A view that places it hides the switch;
    // the rest of the bar (versions, rewrite, cancel) can go beside it (`bar`), and shows only while enhancement is on.
    const chip = el('button', null, 'fv-enhance-chip'); chip.type = 'button';
    chip.innerHTML = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" aria-hidden="true"><path d="M12 3.5l1.8 5.2 5.2 1.8-5.2 1.8L12 17.5l-1.8-5.2-5.2-1.8 5.2-1.8z"/><path d="M18.5 15.5l.6 1.6 1.6.6-1.6.6-.6 1.6-.6-1.6-1.6-.6 1.6-.6z"/></svg>';
    chip.append(el('span', t('Enhance', '提示词增强')));
    chip.setAttribute('aria-label', t('Prompt enhancement', '提示词增强'));
    chip.dataset.fvTipName = label.dataset.fvTipName; chip.dataset.fvTipUse = label.dataset.fvTipUse;
    chip.onclick = () => { if (!toggle.disabled) toggle.click(); };
    const tabs = el('div', null, 'fv-enhance-tabs'); tabs.setAttribute('role', 'group'); tabs.setAttribute('aria-label', t('Prompt version', '提示词版本'));
    const buttons = {};
    for (const [name, text] of [['original', t('Original', '原文')], ['rewritten', t('Enhanced', '增强后')]]) {
        const b = el('button', text); b.type = 'button'; buttons[name] = b; tabs.append(b);
        b.dataset.fvTipName = text;
        b.dataset.fvTipUse = name === 'original' ? t('Show the prompt as written', '显示原始提示词') : t('Show the rewritten prompt', '显示增强后的提示词');
        b.onclick = () => { if (running) cancelJob().catch(() => {}); versions.select(name); apply(); };
    }
    const redo = el('button', t('Rewrite', '立即增强'), 'fv-quiet'); redo.type = 'button';
    redo.classList.add('fv-enhance-redo');
    redo.dataset.fvTipName = t('Rewrite', '立即增强'); redo.dataset.fvTipUse = t('Rewrite the prompt again', '重新增强提示词');
    redo.innerHTML = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 11a8 8 0 1 0-2.3 6M20 4v7h-7"/></svg>';
    const cancel = el('button', t('Cancel', '取消'), 'fv-quiet'); cancel.type = 'button';
    cancel.dataset.fvTipName = t('Cancel', '取消'); cancel.dataset.fvTipUse = t('Stop rewriting; keep the prompt as written', '停止增强，保留原来的提示词');
    const status = el('div', null, 'fv-enhance-status'); status.setAttribute('role', 'status');
    const statusText = el('span', null, 'fv-enhance-status-text');
    // A short Russian or Ukrainian word stays with the word after it each time the line changes (only those languages).
    keepShortWordsIn(statusText);
    const meter = el('div', null, 'fv-enhance-meter'), fill = el('i');
    meter.setAttribute('role', 'progressbar'); meter.setAttribute('aria-valuemin', '0'); meter.setAttribute('aria-valuemax', '100');
    // The shared "Report a problem" button, handed in by the page.
    // Feedback quotes the line without the names of the user's other programs.
    let quoted = '', undoState = null;
    const report = issueButton ? issueButton(t, () => ({where: ['Prompt enhancement', '提示词增强'], message: quoted, facts: memoryFacts})) : document.createElement('span');
    report.hidden = true;
    // "Undo" after a description was filled in (reverse prompt): a text key beside the line (after the report key: the line's children keep their places, and the two are never shown together).
    const undoKey = el('button', t('Undo', '撤销'), 'fv-enhance-undo'); undoKey.type = 'button'; undoKey.hidden = true;
    meter.append(fill); status.append(statusText, meter, report, undoKey);
    // One place sets what the status line says and how it looks.
    function show(text, state = '', fraction = null, quote = text, offerReport = true) {
        staleShown = false;  // anything said next replaces the notice about an outdated rewrite
        if (downloadOnly) { publishModel({text: text || ''}); return; }
        busyNoteShown = false;
        wordsShown = false; delete status.dataset.words;
        statusText.textContent = text || '';
        undoKey.hidden = true; undoState = null;
        quoted = quote || '';
        status.dataset.state = text ? state : '';
        report.hidden = !text || state !== 'error' || !offerReport;
        meter.hidden = state !== 'progress';
        meter.dataset.indeterminate = String(fraction === null);
        if (fraction === null) { meter.removeAttribute('aria-valuenow'); fill.style.width = ''; }
        else { const percent = Math.round(100 * Math.max(0, Math.min(1, fraction))); meter.setAttribute('aria-valuenow', String(percent)); fill.style.width = percent + '%'; }
    }
    // A video that is made with its own sound: when the prompt asks someone to speak without the words, the line says
    // to write them (speech() tells whether this video's sound comes from the prompt). Only when the line is free, the
    // enhancement is off and typing has paused; it goes as soon as the words are there.
    let wordsShown = false, wordsTimer = 0;
    const wordsText = () => t('The prompt does not include the words to be spoken, so the voice may not say real words. Put the exact words in quotation marks.', '提示词里没有写出要说的话，生成的人声可能听不出在说什么。请用引号写出原话。');
    function checkWords() {
        clearTimeout(wordsTimer);
        if (disposed) return;
        const wanted = Boolean(speech?.()) && !versions.value.enabled && !running && versions.value.selected === 'original'
            && speechWithoutWords(input.value);
        if (wanted && !wordsShown && !statusText.textContent) { show(wordsText(), 'note', null, '', false); wordsShown = true; status.dataset.words = 'true'; }
        else if (!wanted && wordsShown) show('');
        if (!wordsShown) delete status.dataset.words;
    }
    function typedWords() {
        // Gone at once when the words are written or the speaking word deleted; shown only once typing pauses.
        if (wordsShown && !speechWithoutWords(input.value)) checkWords();
        clearTimeout(wordsTimer);
        wordsTimer = setTimeout(checkWords, WORDS_CHECK_MS);
    }
    const install = el('div', null, 'fv-enhance-install'); install.hidden = true; install.tabIndex = -1;
    const detail = el('p');
    const agree = el('button', t('Download and enable', '下载并启用'), 'fv-primary'); agree.type = 'button';
    const decline = el('button', t('Not now', '暂不启用'), 'fv-quiet'); decline.type = 'button';
    const license = el('a', 'Apache 2.0'); license.href = 'https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct'; license.target = '_blank'; license.rel = 'noopener noreferrer';
    const actions = el('div', null, 'fv-enhance-install-actions'); actions.append(agree, decline, license);
    install.append(detail, actions);
    bar.append(label, tabs, redo, cancel); element.append(bar, editor || input, status, install);
    let disposed = false, token = '', job = '', running = null, consent = null, cancelling = false, waiting = false, replacing = false, staleShown = false;
    let retryWait = null;
    // A task the page cannot see (another workflow, another window) made the server answer busy: the key waits a while.
    const SERVER_BUSY_MS = 15000, BLOCKED_NOTE_MS = 3000;
    let serverBusyUntil = 0, busyTimer = 0, noteTimer = 0;
    // The line says a running task held a rewrite or a prompt from media back: it goes by itself once nothing holds.
    let busyNoteShown = false;
    const heldBack = () => { serverBusyUntil = Date.now() + SERVER_BUSY_MS; clearTimeout(busyTimer); busyTimer = setTimeout(render, SERVER_BUSY_MS); };
    // busyReason(true) is the status line's sentence, busyReason() the key card's.
    const blockedWhy = (line = false) => String(busyReason(line) || '') || (Date.now() < serverBusyUntil ? errorText({message: 'busy'}) : '');
    let downloadOnly = false, pausing = false, modelReading = null;
    // prestart: the server's prestart phase, which decides how long a rewrite takes (timing.py: cold or prestarted).
    const modelState = {info: null, text: '', busy: false, prestart: null}, modelListeners = new Set();
    function publishModel(change) {
        Object.assign(modelState, change);
        if (!disposed) for (const listener of modelListeners) listener(modelState);
    }
    // Share status with the length notice, including installs started by enhancement.
    function readModel() {
        if (modelReading) return modelReading;
        modelReading = (async () => {
            const reply = await api.fetchApi('/freevideo/prompt-vlm');
            const info = await reply.json();
            if (!reply.ok) throw new Error(info.error || 'request_failed');
            token = info.token;
            if (info.ram_bytes) ramBytes = info.ram_bytes;
            publishModel({info, ...(info.prestart ? {prestart: info.prestart} : {})});
            return info;
        })().catch(error => { publishModel({info: null}); throw error; }).finally(() => { modelReading = null; });
        return modelReading;
    }
    const prestart = promptPrestart(api, node.id, () => versions.value.enabled, () => !disposed && !input.disabled,
        state => { if (state?.phase && !disposed) publishModel({prestart: state.phase}); });
    // The time beside Generate counts a rewrite only from what the server says it takes here: read it once now.
    if (versions.value.enabled) void readModel().catch(() => {});
    const onFocus = () => { if (versions.value.enabled) void prestart.request(); };
    input.addEventListener('focus', onFocus);
    if (versions.value.enabled) void prestart.request();
    // Available RAM the model needs; the server knows the usual case for this card.
    let ramBytes = 11 * 2 ** 30;
    // Readings of a failed rewrite for the feedback form: numbers, states and fixed check names only.
    let memoryFacts = null;
    // The old page has no one-click clean up: its memory sentences never name one (app/src/prompt-help/words.js helpWords).
    const clean = () => false;
    const MEMORY_FACTS = ['gpu_total_bytes', 'gpu_free_before_load_bytes', 'gpu_allocator_budget_bytes', 'gpu_free_needed_text_only_bytes', 'gpu_free_needed_with_images_bytes',
        'placement_refused', 'gpu_free_bytes', 'gpu_allocator_ooms', 'idle_release', 'idle_release_seconds',
        'idle_release_gpu_free_before_bytes', 'idle_release_gpu_free_after_bytes',
        'gpu_peak_allocated_bytes', 'gpu_peak_reserved_bytes', 'image_count', 'input_tokens', 'weights', 'vision_device', 'kv_reserve', 'stage', 'platform',
        'gpu_non_allocator_reserve_bytes', 'extra_vram_reserve_bytes',
        'streamed_layers', 'available_memory_at_start_bytes', 'available_memory_before_load_bytes',
        'gpu_name', 'gpu_capability', 'torch_version', 'transformers_version', 'cuda_version',
        'gpu_reserved_bytes', 'gpu_allocated_bytes', 'gpu_outside_allocator_bytes', 'gpu_alloc_retries', 'sdp_switches', 'oom_tried_bytes'];
    const factsOf = diagnostics => Object.fromEntries(MEMORY_FACTS.filter(key => ['number', 'string'].includes(typeof diagnostics?.[key]))
        .map(key => [key, diagnostics[key]]));
    // Where the worker failed: exception class and the last stack frames as module:function:line, no paths and no message text.
    const plainName = value => typeof value === 'string' && /^[A-Za-z_][\w.]{0,60}$/.test(value) ? value : null;
    const failureOf = row => {
        const frames = (Array.isArray(row?.error_details) ? row.error_details : []).map(frame => [plainName(frame?.module), plainName(frame?.function), frame?.line])
            .filter(([module, name, line]) => module && name && Number.isInteger(line)).slice(-5).map(([module, name, line]) => `${module}:${name}:${line}`);
        return Object.assign(plainName(row?.exception) ? {failure_exception: row.exception} : {}, ['allocator', 'cuda_runtime'].includes(row?.oom_source) ? {oom_source: row.oom_source} : {},
            frames.length ? {failure_location: frames.join(' > ')} : {});
    };
    // The output check that rejected a rewrite: its fixed name and category, never text of the prompt or the draft.
    const CHECK_LABELS = {length: ['it came out too long or empty', '过长或为空'], structure: ['some sections were missing or out of place', '分段缺失或错位'],
        timing: ['a time point was lost or went past the end of the video', '时间点丢失或超出视频时长'],
        media: ['a media reference was left out or wrong', '漏掉或写错了素材引用'], text: ['quoted text was left out or changed', '漏掉或改动了引号里的文字'],
        dialogue: ['the spoken lines were out of order', '台词顺序被打乱']};
    const checkOf = row => {
        const found = row?.output_rejection, name = found?.condition;
        return typeof name === 'string' && /^[a-z0-9_]{1,40}$/.test(name) && Object.hasOwn(CHECK_LABELS, found.category)
            ? {name, category: found.category, retried: found.retried === true} : null;
    };
    // The feedback carries only the check's name, its category and whether the retry had run; the local counts stay on this computer.
    const checkFacts = check => ({check: check.name, check_category: check.category, check_retried: check.retried});
    // Media labels the rewrite left out that the engine added at the end of the scene: labels only; the note writes them
    // as the box does (restore: "@Image2" on the picture page).
    const addedOf = row => (Array.isArray(row?.diagnostics?.references_added) ? row.diagnostics.references_added : [])
        .filter(each => typeof each === 'string' && /^<(?:Picture|Video|Audio) \d{1,2}>$/.test(each)).slice(0, 16);
    const addedText = labels => labels.length === 1
        ? t('The rewrite left out {label}; it was added at the end.', '增强时漏掉了 {label}，已补在末尾。', { label: labels[0] })
        : t('The rewrite left out {labels}; they were added at the end.', '增强时漏掉了 {labels}，已补在末尾。',
            { labels: labels.slice(0, -1).join(t(', ', '、')) + t(' and ', '、') + labels.at(-1) });
    // The rewrite would have lost the prompt's fixed time points (#1530), or shown something else than it names, so the
    // engine kept the person's own text: a note, not a failure.
    const keptOf = row => row?.diagnostics?.timing_kept_original === true ? 'timing' : row?.diagnostics?.subject_kept_original === true ? 'subject' : null;
    const keptText = kind => kind === 'subject'
        ? t('The rewrite did not match what your prompt describes, so your original text was kept.', '增强后的内容与原文不符，因此保留了原文。')
        : t('Rewriting would have lost the time points in your prompt, so your original text was kept.', '增强会丢失原文中的时间点，因此保留了原文。');
    // A request past the input limit: its token count, the limit and the number of pictures, whole numbers only.
    const contextOf = row => {
        const found = row?.context, whole = value => Number.isInteger(value) && value >= 0;
        return found && whole(found.input_tokens) && whole(found.input_limit) && found.input_limit > 0 && whole(found.image_count)
            ? {input_tokens: found.input_tokens, input_limit: found.input_limit, image_count: found.image_count} : null;
    };
    // The message says only how far over the limit the request is; the token counts go to the feedback form.
    const contextNumbers = error => ({ percent: String(Math.max(1, Math.ceil((error.context.input_tokens - error.context.input_limit) / error.context.input_limit * 100))) });
    // Errors whose cause is known and that the user can fix in the prompt offer no "Report a problem".
    const ownFix = error => ['invalid_prompt', 'too_many_images', 'busy', 'stale'].includes(error?.message) || (error?.message === 'context_length' && Boolean(error?.context));
    const gib = value => String(Math.round(value / 2 ** 30));
    // What loading needs beside what is free, null when that is not known. Needed is rounded up and free down, so it never says 4 GB of 4.0 GB.
    const memoryOf = row => ({ ramBytes: row?.diagnostics?.ram_required_bytes, ramFree: [row?.ram_wait?.enough === false ? row.ram_wait.free_bytes : null, row?.diagnostics?.ram_available_bytes]
        .find(free => free > 0 && free < row?.diagnostics?.ram_required_bytes) });
    const ramOf = error => error?.ramFree > 0 && error.ramFree < error.ramBytes
        ? { need: String(Math.ceil(error.ramBytes / 2 ** 30 * 10) / 10), free: (Math.floor(error.ramFree / 2 ** 30 * 10) / 10).toFixed(1) } : null;
    // Mentions are counted as the character descriptions they expand to, so the count can exceed what the box shows.
    const tooLong = error => ({ number: error.characters.toLocaleString('en-US') });
    // Unknown codes keep the server's own reason, without paths, so the user can quote it.
    // Other programs holding graphics memory, as the server measured them; no-break spaces keep name, size and unit on one line.
    // The one or two programs holding the most, in the one-click clean up's own words.
    const mostUse = holders => {
        const top = (Array.isArray(holders) ? holders : []).filter(row => row?.name && row.bytes > 0)
            .sort((a, b) => b.bytes - a.bytes).slice(0, 2)
            .map(row => ({ name: String(row.name).slice(0, 60), gb: `${(row.bytes / 2 ** 30).toFixed(1)}\u00a0GB` }));
        return top.length > 1 ? t('{app1} ({gb1}) and {app2} ({gb2}) use the most.', '占用最多的是 {app1}（{gb1}）、{app2}（{gb2}）。',
            { app1: top[0].name, gb1: top[0].gb, app2: top[1].name, gb2: top[1].gb })
            : top.length ? t('{app1} ({gb1}) uses the most.', '占用最多的是 {app1}（{gb1}）。', { app1: top[0].name, gb1: top[0].gb }) : '';
    };
    const holderNames = holders => (Array.isArray(holders) ? holders : []).slice(0, 3)
        .map(row => `${String(row?.name || '').slice(0, 60)}\u00a0${((row?.bytes || 0) / 2 ** 30).toFixed(1)}\u00a0GB`).join(t(', ', '、'));
    // Closing the listed programs frees only what they hold: when that is less than the model was short, naming them
    // would send the user to close programs for nothing, so the sentence says how much is missing instead (null: say the programs).
    const shortOf = error => {
        const short = error?.short, listed = (Array.isArray(error?.holders) ? error.holders : [])
            .reduce((sum, row) => sum + (Number.isFinite(row?.bytes) && row.bytes > 0 ? row.bytes : 0), 0);
        return Number.isFinite(short) && short > 0 && short > listed ? { short: Math.max(0.1, short / 2 ** 30).toFixed(1) } : null;
    };
    const reasonOf = error => String(error?.message || '').replace(/[A-Za-z]:[\\/][^\s'"]*|\/[^\s'"]+\/[^\s'"]*/g, '').replace(/\s+/g, ' ').trim().slice(0, 120);
    // A dropped request names a browser extension only when the error carries evidence of one.
    const networkText = error => {
        const found = detectBrowserExtension(error);
        return found ? browserExtensionAdvice(found, t).summary : connectionLostText(t);
    };
    const errorText = error => isNetworkTypeError(error) ? networkText(error) : ({
        busy: t('A task is running. Enhancement is available when it finishes.', '当前有任务正在运行，完成后才能增强提示词。'),
        prompt_required: t('Type a prompt first; enhancement rewrites it before generating.', '请先输入提示词，生成前会自动增强。'),
        setup_required: t('Complete FreeVideo installation first.', '请先完成 FreeVideo 安装。'),
        model_missing: t('Download the optional model to enable enhancement.', '下载可选模型后可启用。'),
        download_failed: t('Download paused. Retry to resume.', '下载已暂停，重试可继续。'),
        disk_space: t('Not enough disk space to download the prompt model. Free up some space, then try again.', '磁盘空间不足，未能下载提示词模型。请清理出空间后重试。'),
        ram_space: ramOf(error)
            ? [t('Loading the rewriting model needs about {need} GB of free RAM, and only about {free} GB is free.', '提示词增强模型加载需约 {need} GB 可用内存，现在只有约 {free} GB。', ramOf(error)), clean()
                ? t('Click "Clean up" first, then rewrite again.', '请先点“一键清理”，再重新增强。') : t('Rewrite again, or use the original.', '可重新增强，或使用原文。')].join(t(' ', ''))
            : t('This model needs about {size} GB of available RAM to load. You can keep using the original.', '此模型加载需约 {size} GB 可用内存，可先使用原文生成。', { size: gib(error?.ramBytes || ramBytes) }),
        unsupported_media: t('Enhancement can read only images and videos added in Media. You can keep using the original.', '提示词增强只能读取素材中添加的图片和视频，可先使用原文生成。'),
        connected_media: t('Enhancement cannot read connected nodes. Add images or videos in Media, or use the original.', '提示词增强读不到连接节点的素材，请在素材中添加图片或视频，或使用原文。'),
        audio_media: t('Enhancement cannot read audio. Add images or videos in Media, or use the original.', '提示词增强读不到音频，请在素材中添加图片或视频，或使用原文。'),
        unreadable_video: t('Could not read a frame from this video. Replace it with another video or an image, or use the original.', '无法读取这个视频的画面，请换一个视频或图片，或使用原文。'),
        too_many_images: t('Use up to 8 reference images for enhancement.', '提示词增强暂支持最多 8 张参考图。'),
        invalid_prompt: error?.characters ? (error.expanded
            ? t('The prompt and character prompts have {number} characters; enhancement supports up to 12,000. Shorten it or use the original.', '提示词连同角色提示词共 {number} 字符，提示词增强最多支持 12,000 字符，请精简或使用原文。', tooLong(error))
            : t('The prompt has {number} characters; enhancement supports up to 12,000. Shorten it or use the original.', '提示词共 {number} 字符，提示词增强最多支持 12,000 字符，请精简或使用原文。', tooLong(error)))
            : t('Enter a prompt of up to 12,000 characters.', '请输入不超过 12,000 字符的提示词。'),
        invalid_output: error?.check
            ? t('The rewrite was incomplete: {reason}. Use the original or edit the prompt.', '增强结果不完整：{reason}。请使用原文，或修改提示词。',
                { reason: t(...CHECK_LABELS[error.check.category]) })
            : t('The rewrite was incomplete. Use the original or edit the prompt.', '增强结果不完整。请使用原文，或修改提示词。'),
        invalid_request: t('Rewriting does not support this model or aspect ratio. Change it or use the original.', '当前模型或画幅不支持增强，请更换或使用原文。'),
        context_length: error?.context?.image_count === 0
            ? t('The prompt is about {percent}% over the rewriting limit. Shorten it or use the original.', '提示词超出增强上限约 {percent}%，请精简提示词或使用原文。', contextNumbers(error))
            : error?.context
            ? t('The prompt and references are about {percent}% over the rewriting limit. Shorten the prompt or use fewer references, or use the original.',
                '提示词和参考图超出增强上限约 {percent}%，请精简提示词或减少参考图，或使用原文。', contextNumbers(error))
            : t('The scene is too long for this model. Shorten it or use the original.', '内容超出提示词增强模型的容量，请精简或使用原文。'),
        out_of_memory: shortOf(error)
            ? t('Not enough graphics memory to rewrite: about {short}\u00a0GB more is needed. Use the original.',
                '显存不足，无法增强：还差约 {short}\u00a0GB。请使用原文。', shortOf(error))
            : mostUse(error?.holders)
            ? [t('Not enough graphics memory to rewrite.', '显存不足，无法增强。'), mostUse(error.holders), clean()
                ? t('Click "Clean up" first, then rewrite again, or use the original.', '请先点“一键清理”，再重新增强，或使用原文。')
                : t('Rewrite again, or use the original.', '可重新增强，或使用原文。')].join(t(' ', ''))
            : clean() ? t('Not enough memory to rewrite. Click "Clean up" first, then rewrite again.', '增强时内存不足。请先点“一键清理”，再重新增强。')
            : t('Not enough memory to rewrite. Use the original.', '增强时内存不足。请使用原文。'),
        timeout: t('Rewriting took too long. Retry or use the original.', '提示词增强超时，请重试或使用原文。'),
        stale: t('The prompt or references changed. Rewrite again to use the current scene.', '原文或素材已更改，可按当前内容重新增强。'),
        cancelled: t('Canceled. Your original prompt is retained.', '已取消，原文已保留。'),
        worker_cleanup_failed: t('The rewrite did not end properly. Restart FreeVideo before generating.', '提示词增强没有正常结束，请重启 FreeVideo 后再生成。'),
    }[error?.message] || (reasonOf(error)
        ? t('Could not enhance the prompt: {reason}. Retry or switch enhancement off to use the original.', '暂时无法增强。原因：{reason}。请重试，或关闭增强直接用原文。', { reason: reasonOf(error) })
        : t('Could not enhance the prompt. Retry or switch enhancement off to use the original.', '暂时无法增强，请重试，或关闭增强直接用原文。')));
    // After falling back the original is already in use, so only the reason and the next useful step are shown.
    const fallbackText = error => isNetworkTypeError(error) ? networkText(error) : ({
        busy: t('A task is running, so the prompt cannot be rewritten.', '当前有任务正在运行，无法增强。'),
        setup_required: t('Rewriting is available after FreeVideo installation is complete.', 'FreeVideo 安装完成后才能增强。'),
        model_missing: t('Rewriting needs the optional model. Download it to enable rewriting.', '提示词增强需要可选模型，下载后可用。'),
        download_failed: t('The optional model download paused. Retry to resume.', '可选模型下载已暂停，重试可继续下载。'),
        disk_space: t('Not enough disk space to download the prompt model. Free up some space, then try again.', '磁盘空间不足，未能下载提示词模型。请清理出空间后重试。'),
        ram_space: ramOf(error)
            ? [t('Loading the rewriting model needs about {need} GB of free RAM, and only about {free} GB is free.', '提示词增强模型加载需约 {need} GB 可用内存，现在只有约 {free} GB。', ramOf(error)), clean()
                ? t('Click "Clean up" first, then rewrite again.', '请先点“一键清理”，再重新增强。') : ''].filter(Boolean).join(t(' ', ''))
            : t('The rewrite model needs about {size} GB of available RAM to load.', '提示词增强模型加载需约 {size} GB 可用内存。', { size: gib(error?.ramBytes || ramBytes) }),
        invalid_prompt: error?.characters ? (error.expanded
            ? t('The prompt and character prompts have {number} characters; rewriting supports up to 12,000. Shorten it before rewriting again.', '提示词连同角色提示词共 {number} 字符，增强最多支持 12,000 字符，精简后可再增强。', tooLong(error))
            : t('The prompt has {number} characters; rewriting supports up to 12,000. Shorten it before rewriting again.', '提示词共 {number} 字符，增强最多支持 12,000 字符，精简后可再增强。', tooLong(error)))
            : t('Rewriting supports prompts of up to 12,000 characters.', '提示词增强最多支持 12,000 字符。'),
        invalid_output: error?.check
            ? t('The rewrite was incomplete: {reason}.', '增强结果不完整：{reason}。', { reason: t(...CHECK_LABELS[error.check.category]) })
            : t('The rewrite was incomplete.', '增强结果不完整。'),
        invalid_request: t('Rewriting does not support this model or aspect ratio.', '当前模型或画幅不支持增强。'),
        context_length: error?.context?.image_count === 0
            ? t('The prompt is about {percent}% over the rewriting limit. Shorten it before rewriting again.', '提示词超出增强上限约 {percent}%，精简后可再增强。', contextNumbers(error))
            : error?.context
            ? t('The prompt and references are about {percent}% over the rewriting limit. Shorten them before rewriting again.', '提示词和参考图超出增强上限约 {percent}%，精简后可再增强。', contextNumbers(error))
            : t('The scene is too long for the rewrite model.', '内容超出提示词增强模型的容量。'),
        out_of_memory: shortOf(error)
            ? t('Not enough graphics memory to rewrite: about {short}\u00a0GB more is needed.',
                '显存不足，无法增强：还差约 {short}\u00a0GB。', shortOf(error))
            : mostUse(error?.holders)
            ? [t('Not enough graphics memory to rewrite.', '显存不足，无法增强。'), mostUse(error.holders), clean()
                ? t('Click "Clean up" first, then rewrite again.', '请先点“一键清理”，再重新增强。') : ''].filter(Boolean).join(t(' ', ''))
            : clean() ? t('Not enough memory to rewrite. Click "Clean up" first, then rewrite again.', '增强时内存不足。请先点“一键清理”，再重新增强。')
            : t('Not enough memory to rewrite.', '增强时内存不足。'),
        timeout: t('Rewriting took too long.', '提示词增强超时。'),
        unsupported_media: errorText(error), too_many_images: errorText(error), stale: errorText(error),
        connected_media: errorText(error), audio_media: errorText(error), unreadable_video: errorText(error),
        worker_cleanup_failed: errorText(error),
    }[error?.message] || (reasonOf(error) ? t('The rewrite failed: {reason}.', '增强失败，原因：{reason}。', { reason: reasonOf(error) }) : t('The rewrite failed.', '增强失败。')));
    function save(changed = true) {
        node.properties ||= {};
        node.properties.freevideo_prompt_versions = {...versions.value};
        node.graph?.change();
        if (changed) onChange();
    }
    function render() {
        if (busyNoteShown && !running && !blockedWhy()) show('');
        toggle.checked = Boolean(versions.value.enabled);
        label.title = input.disabled ? '' : enhancementHint;
        tabs.hidden = !versions.value.rewritten;
        for (const [name, b] of Object.entries(buttons)) {
            b.setAttribute('aria-pressed', String(versions.value.selected === name));
            b.disabled = input.disabled || (name === 'rewritten' && !versions.value.enabled);
        }
        // Nothing to rewrite in an empty box: no key and no line for it (the rewrite runs once there is text).
        redo.hidden = !versions.value.enabled || Boolean(running) || !versions.value.original.trim(); redo.disabled = input.disabled;
        const rewriteLabel = versions.value.rewritten ? t('Rewrite again', '重新增强') : t('Rewrite', '立即增强');
        redo.title = input.disabled ? '' : rewriteLabel;
        redo.setAttribute('aria-label', rewriteLabel);
        const why = blockedWhy();
        redo.setAttribute('aria-disabled', String(Boolean(why)));
        if (why) { redo.dataset.fvTipWhy = why; redo.setAttribute('aria-description', why); }
        else { delete redo.dataset.fvTipWhy; redo.removeAttribute('aria-description'); }
        cancel.hidden = !running || install.hidden === false; cancel.disabled = cancelling;
        cancel.title = cancelling ? t('Canceling…', '正在取消…') : '';
        element.dataset.busy = String(Boolean(running));
        element.dataset.enabled = String(Boolean(versions.value.enabled));
        chip.setAttribute('aria-pressed', String(toggle.checked)); chip.disabled = toggle.disabled;
        bar.dataset.enabled = String(Boolean(versions.value.enabled)); bar.dataset.busy = String(Boolean(running));
    }
    function apply() { input.value = versions.text(); setText(input.value); save(); render(); }
    let silent = false, undoTimer = 0;
    function changed() {
        if (silent) return;
        // Ctrl+Z (or typing the old words back) while Undo is offered brings the saved versions back too, as the Undo key does.
        if (undoState && !undoKey.hidden && input.value === undoState.before) {
            const {snapshot} = undoState; show('');
            versions.value = snapshot; setText(input.value); save(); render();
            return;
        }
        if (!undoKey.hidden) show('');
        if (waiting) { waiting = false; show(''); }
        if (staleShown) { staleShown = false; show(''); }
        versions.edit(input.value, replacing || !input.value.trim()); replacing = false; save(); render();
    }
    const replace = () => { replacing = input.value.length > 0 && input.selectionStart === 0 && input.selectionEnd === input.value.length; };
    input.addEventListener('beforeinput', replace);
    input.addEventListener('input', changed);
    if (speech) { input.addEventListener('input', typedWords); input.addEventListener('blur', checkWords); }
    async function post(action, body) {
        const reply = await api.fetchApi('/freevideo/prompt-vlm/' + action, {method: 'POST',
            headers: {'Content-Type': 'application/json', 'X-FreeVideo-Prompt': token}, body: JSON.stringify(body)});
        const data = await reply.json();
        if (!reply.ok) throw new Error(data.error || 'request_failed');
        return data;
    }
    async function cancelJob() {
        cancelling = true; retryWait?.(); consent?.(false); consent = null; render();
        const request = running;
        try { if (job) await post('cancel', {job}); }
        catch (error) { if (running === request) { cancelling = false; render(); } throw error; }
    }
    cancel.onclick = () => cancelJob().catch(error => { show(errorText(error), 'error'); });
    // Preparing and rewriting are background work, so the line says nothing while they run (Cancel shows meanwhile);
    // the clock only clears what an earlier step said. `pause` hands the line to the download or memory wait.
    function waitClock() {
        let phase = 'preparing';
        const quiet = () => { if (phase && !disposed && !cancelling) show(''); };
        const clock = {
            set(next) { const changed = next !== phase; phase = next; if (changed) quiet(); },
            pause() { phase = ''; },
            restart() { phase = 'preparing'; quiet(); },
            stop() { phase = ''; },
        };
        quiet();
        return clock;
    }
    async function poll(action, body, clock = null) {
        if (disposed || cancelling) throw new Error('cancelled');
        const started = await post(action, body); job = started.job;
        let failures = 0;
        if (disposed || cancelling) await post('cancel', {job});
        try {
            for (;;) {
                if (disposed || cancelling) throw new Error('cancelled');
                let row;
                try { row = await post('status', {job}); failures = 0; }
                catch (error) {
                    if (disposed || cancelling) throw new Error('cancelled');
                    if (!isNetworkTypeError(error) || ++failures > 3) throw error;
                    // Retry status reads only; submitting again could start a second job.
                    await new Promise(resolve => {
                        const done = () => { clearTimeout(timer); retryWait = null; resolve(); };
                        const timer = setTimeout(done, 1000);
                        retryWait = done;
                    });
                    continue;
                }
                if (disposed || cancelling) throw new Error('cancelled');
                if (row.rewrite_report_id) {
                    node.properties.freevideo_prompt_report = row.rewrite_report_id;
                    node.graph?.change();
                    onReport(row);
                }
                if (row.phase === 'complete') {
                    // This rewrite is now one of this computer's own: the next estimate reads it (and a new prestart).
                    void readModel().catch(() => {});
                    return row;
                }
                if (row.phase === 'failed') {
                    const check = row.error === 'invalid_output' ? checkOf(row) : null;
                    const context = row.error === 'context_length' ? contextOf(row) : null;
                    memoryFacts = row.error === 'out_of_memory' ? {...factsOf(row.diagnostics), ...failureOf(row)} : check ? checkFacts(check) : context ? {...context} : null;
                    throw Object.assign(new Error(row.error || 'rewrite_failed'), {...memoryOf(row), holders: row.gpu_holders, short: row.gpu_short_bytes, check, context});
                }
                if (row.phase === 'cancelled') throw new Error(action === 'install' ? 'download_failed' : 'cancelled');
                if (disposed) throw new Error('cancelled');
                if (row.phase === 'download') {
                    clock?.pause();
                    showDownload(row.done || 0, row.total || 0);
                } else if (row.phase === 'waiting_gpu') {
                    clock?.pause();
                    // The rewrite starts by itself once enough graphics memory is free.
                    const short = Math.max(0.1, (row.gpu_short_bytes || 0) / 2 ** 30).toFixed(1), names = holderNames(row.gpu_holders);
                    show(names ? t('Waiting for {short}\u00a0GB more graphics memory to rewrite. In use: {names}.', '显存不足，再空出 {short}\u00a0GB 后自动增强。正在占用：{names}。', { short, names })
                        : t('Waiting for {short}\u00a0GB more graphics memory to rewrite.', '显存不足，再空出 {short}\u00a0GB 后自动增强。', { short }), 'progress');
                } else if (action !== 'install') {
                    clock?.set(row.phase === 'rewriting' ? 'rewriting' : 'preparing', row.phase);
                }
                await new Promise(resolve => setTimeout(resolve, 400));
            }
        } catch (error) {
            // Losing a status reply must not leave an invisible model running.
            await post('cancel', {job}).catch(() => {});
            throw error;
        } finally { job = ''; }
    }
    function showDownload(done, total) {
        const size = value => (value / 1e9).toFixed(1);   // decimal, as every download size
        const text = t('Downloading the model · {done} / {total} GB', '正在下载模型 · {done} / {total} GB', { done: size(done), total: size(total) });
        publishModel({text}); show(text, 'progress', done / (total || 1));
    }
    async function installModel(info) {
        if (info.ready) return true;
        const model = String(info.model || 'Qwen/Qwen3-VL-4B-Instruct').split('/').pop().replace(/-Instruct$/, '');
        detail.textContent = t('Local model {model} · {size} GB download · needs {ram} GB free RAM. Your prompt and images stay on this computer.',
            '本地模型 {model} · 下载 {size} GB · 需 {ram} GB 可用内存。提示词和图片只在本机处理。', { model, size: (info.bytes / 1e9).toFixed(1), ram: gib(ramBytes) });
        agree.textContent = downloadOnly ? t('Download', '下载') : t('Download and enable', '下载并启用');
        // The open panels of the toolbars close for the question (glass/frame_picker.js ASKING), so none covers it; one
        // that held the keyboard (its Download prompt model) hands it to the question.
        const held = globalThis.document?.activeElement?.closest?.('.fvp-pop,[data-fv-pop]');
        install.hidden = false; render();
        if (typeof CustomEvent === 'function') element.dispatchEvent?.(new CustomEvent('freevideo-asking', {bubbles: true}));
        if (held) install.focus?.({preventScroll: true});
        if (downloadOnly) install.scrollIntoView({block: 'nearest'});
        const accepted = await new Promise(resolve => { consent = resolve; agree.onclick = () => resolve(true); decline.onclick = () => resolve(false); });
        consent = null; install.hidden = true; render();
        if (!accepted || disposed || cancelling) return false;
        publishModel({busy: true}); showDownload(0, info.bytes || 0);
        try {
            await poll('install', {accept_download: true});
            // A complete install is already authoritative; refresh metadata as well.
            publishModel({info: {...info, ready: true}, text: ''});
            await readModel().catch(() => {});
        } catch (error) {
            publishModel({text: errorText(pausing ? {message: 'download_failed'} : error)});
            throw error;
        } finally { publishModel({busy: false}); }
        return true;
    }
    function downloadModel() {
        if (running || disposed) return;
        downloadOnly = true; cancelling = false;
        running = Promise.resolve().then(async () => {
            const info = await readModel();
            if (!disposed && !cancelling) await installModel(info);
        }).catch(error => { if (!disposed) show(errorText(pausing ? {message: 'download_failed'} : error)); }).finally(() => {
            running = null; downloadOnly = false; cancelling = false; pausing = false; install.hidden = true; render();
        });
        render();
        return running;
    }
    async function stopped(id) {
        // The engine is free again once the server reports the download job ended (at most 10 s).
        for (let i = 0; id && !disposed && i < 40; i++) {
            const row = await post('status', {job: id}).catch(() => null);
            if (!row || ['complete', 'failed', 'cancelled'].includes(row.phase)) return;
            await new Promise(resolve => setTimeout(resolve, 250));
        }
    }
    async function enhance() {
        if (running) return running;
        if (!versions.value.original.trim()) {
            // An empty prompt is not a problem to report: the rewrite runs once there is text, before generating.
            waiting = true; show(''); input.focus();
            throw new Error('prompt_required');
        }
        cancelling = false; memoryFacts = null;
        const execute = async () => {
            if (disposed || cancelling) throw new Error('cancelled');
            versions.value.useOriginal = false;
            const scene = context(), key = versions.key(scene), original = versions.value.original, edits = versions.value.edits;
            // The same words and settings once more: the person wants other words than the ones there (rules.request).
            const again = Boolean(versions.value.rewritten) && versions.value.context === key;
            // The server counts what it receives, which includes the character descriptions the mentions are written out as.
            const text = prepare(original), characters = [...text].length;
            if (characters > PROMPT_LIMIT) throw Object.assign(new Error('invalid_prompt'), {characters, expanded: text !== original});
            const clock = waitClock();
            let result;
            try {
                const info = await readModel();
                if (disposed || cancelling) throw new Error('cancelled');
                // The download offer and its progress own the line; the seconds start again after it.
                if (!info.ready) { clock.pause(); show(''); }
                if (!await installModel(info)) {
                    versions.value.enabled = false;
                    versions.select('original'); apply();
                    throw new Error('cancelled');
                }
                if (!info.ready) clock.restart();
                // resolve turns the scene into what the server reads (the image page uploads its pictures here).
                const sent = await resolve(scene);
                if (disposed || cancelling) throw new Error('cancelled');
                result = await poll('rewrite', {text, ...sent, ...(again ? {variation: Math.floor(Math.random() * 2 ** 31)} : {})}, clock);
            } finally { clock.stop(); }
            if (disposed || cancelling) throw new Error('cancelled');
            const restored = restore(result.text);
            if (edits !== versions.value.edits || !versions.accept(key, context(), display(restored), restored)) throw new Error('stale');
            const added = addedOf(result);
            const note = keptOf(result) ? keptText(keptOf(result)) : added.length ? addedText(added.map(restore)) : '';
            apply(); show(note, note ? 'note' : '', null, undefined, false);
        };
        running = Promise.resolve().then(execute).catch(error => {
            // A cancel says nothing. A rewrite the user's own edit outdated is not used, and the line says so (until the
            // next edit or rewrite), so nobody waits for it. A running task is no failure: the line says when the rewrite
            // is available and goes by itself once nothing holds, and the key waits until then. Other failures are said as errors.
            if (error?.message === 'busy') heldBack();
            const outdated = error?.message === 'stale';
            if (!disposed) show(error?.message === 'cancelled' ? '' : errorText(error), outdated || error?.message === 'busy' ? 'note' : 'error', null,
                errorText({name: error?.name, message: error?.message, ramBytes: error?.ramBytes, ramFree: error?.ramFree, characters: error?.characters, expanded: error?.expanded}), !ownFix(error));
            if (error?.message === 'busy') busyNoteShown = true;
            if (!disposed && outdated) staleShown = true;
            throw error;
        }).finally(() => { running = null; cancelling = false; install.hidden = true; render(); });
        render();
        return running;
    }
    // ---- Reverse prompt: a picture or a video becomes a description in the box. ----
    // Pictures: one step, the existing ask action. Videos: the reverse action (frames with their times, then the camera),
    // and where the view writes video prompts (shapeVideo) the existing rewrite action turns it into the model's format.
    const REVERSE_PICTURE = 'Describe this image so that a text-to-image model can recreate it as closely as possible. Cover the main subjects and their appearance, age, clothing, pose and expression; every object and where it is in the frame; the background and setting; lighting and time of day; colour palette; camera angle, shot size and lens feel; and the medium or art style (photo, illustration, 3D render, ink painting and so on). Copy any visible text exactly, inside double quotes. Write one flowing paragraph of plain description, with no lists and no preamble, about 120 to 200 words.';
    const reverseErrorText = error => isNetworkTypeError(error) ? networkText(error) : ({
        busy: t('A task is running. Writing a prompt from media is available when it finishes.', '当前有任务正在运行，完成后才能生成提示词。'),
        setup_required: t('Complete FreeVideo installation first.', '请先完成 FreeVideo 安装。'),
        unreadable_video: t('Could not read frames from this video. Choose another file.', '无法读取这个视频的画面，请换一个文件。'),
        unsupported_media: t('Only images and videos can be turned into a prompt.', '只能用图片或视频生成提示词。'),
        invalid_media: t('Could not read this image. Choose another file.', '无法读取这张图片，请换一个文件。'),
        out_of_memory: shortOf(error)
            ? t('Not enough graphics memory to write the prompt: about {short}\u00a0GB more is needed. Write the prompt yourself instead.',
                '显存不足，无法生成提示词：还差约 {short}\u00a0GB。请自己写提示词。', shortOf(error))
            : mostUse(error?.holders)
            ? [t('Not enough graphics memory to write the prompt.', '显存不足，无法生成提示词。'), mostUse(error.holders), clean()
                ? t('Click "Clean up" first, then write the prompt again.', '请先点“一键清理”，再重新生成提示词。') : t('Try again.', '请重试。')].join(t(' ', ''))
            : clean() ? t('Not enough graphics memory. Click "Clean up" first, then write the prompt again.', '显存不足。请先点“一键清理”，再重新生成提示词。')
            : t('Not enough graphics memory. Try again.', '显存不足。请重试。'),
        ram_space: ramOf(error)
            ? [t('Loading needs about {need} GB of free RAM, and only about {free} GB is free.', '加载需约 {need} GB 可用内存，现在只有约 {free} GB。', ramOf(error)), clean()
                ? t('Click "Clean up" first, then write the prompt again.', '请先点“一键清理”，再重新生成提示词。') : t('Try again.', '请重试。')].join(t(' ', ''))
            : clean()
            ? t('Loading needs about {size} GB of free RAM. Click "Clean up" first, then write the prompt again.', '加载需约 {size} GB 可用内存。请先点“一键清理”，再重新生成提示词。', { size: gib(error?.ramBytes || ramBytes) })
            : t('Not enough free RAM: loading the prompt model needs about {size} GB. Try again, or write the prompt yourself.', '可用内存不足：加载提示词模型约需 {size} GB。请重试，或自己写提示词。', { size: gib(error?.ramBytes || ramBytes) }),
        timeout: t('Took too long. Try again.', '生成提示词超时，请重试。'),
        invalid_output: t('The result was incomplete. Choose another file.', '结果不完整，请换一个文件。'),
        context_length: t('The result was incomplete. Choose another file or a shorter video.', '结果不完整，请换一个文件或更短的视频。'),
        download_failed: t('Download paused. Retry to resume.', '下载已暂停，重试可继续。'),
        disk_space: t('Not enough disk space to download the prompt model. Free up some space, then try again.', '磁盘空间不足，未能下载提示词模型。请清理出空间后重试。'),
        worker_cleanup_failed: t('Writing the prompt did not end properly. Restart FreeVideo before generating.', '提示词生成没有正常结束，请重启 FreeVideo 后再生成。'),
        cancelled: t('Stopped. Your prompt is unchanged.', '已停止，原文已保留。'),
        not_enabled: t('Not enabled. Your prompt is unchanged.', '未启用，原文已保留。'),
    }[error?.message] || (reasonOf(error)
        ? t('Could not write the prompt: {reason}. Try again.', '暂时无法生成提示词。原因：{reason}。请重试。', { reason: reasonOf(error) })
        : t('Could not write the prompt. Try again.', '暂时无法生成提示词，请重试。')));
    const reverseListeners = new Set();
    let reverseState = {state: 'idle', fraction: 0, text: ''};
    const publishReverse = change => {
        reverseState = {...reverseState, noted: false, ...change}; for (const listener of reverseListeners) listener(reverseState);
        globalThis.dispatchEvent?.(new CustomEvent('freevideo-prompt-job', {detail: {active: reverseState.state === 'running', fraction: reverseState.fraction}}));
    };
    // Stage lines and their expected seconds (measured: reading ~2 s, describing ~8 s with the model loaded, camera ~1 s,
    // shaping the H3 prompt ~10 s); the bar runs on those and turns to a back-and-forth when they are overrun.
    function reverseClock(stages) {
        const total = stages.reduce((sum, row) => sum + row.seconds, 0), started = Date.now();
        let stage = stages[0].key, paused = false;
        const tick = () => {
            if (paused || disposed || cancelling) return;
            const elapsed = (Date.now() - started) / 1000;
            const row = stages.find(item => item.key === stage) || stages[0];
            const before = stages.slice(0, stages.indexOf(row)).reduce((sum, item) => sum + item.seconds, 0);
            const within = Math.min(row.seconds, Math.max(0, elapsed - before));
            const fraction = elapsed > total * 1.5 ? null : Math.min(.95, (before + within) / total);
            show(t(row.en, row.zh), 'progress', fraction);
            publishReverse({state: 'running', fraction: fraction === null ? null : fraction, text: t(row.en, row.zh)});
        };
        const timer = setInterval(tick, 250); tick();
        return {
            set(_, raw) { const next = ({starting: 'read', loading: 'read', preparing: 'read', describing: 'describe', camera: 'camera', rewriting: 'shape'})[raw]; if (next && stages.some(item => item.key === next) && stage !== next) { stage = next; tick(); } },
            pause() { paused = true; }, restart() { paused = false; }, stop() { clearInterval(timer); },
        };
    }
    async function reverse(source, {shapeVideo = false} = {}) {
        if (running) return running;
        // Shaping into the model's format only where enhancement is already on: reversing never changes that switch.
        shapeVideo = shapeVideo && Boolean(versions.value.enabled);
        const language = t('en', 'zh');
        cancelling = false; memoryFacts = null;
        const before = input.value, snapshot = JSON.parse(JSON.stringify(versions.value));
        const video = source.kind === 'video';
        const stages = video
            ? [{key: 'read', en: 'Reading the frames…', zh: '正在读取画面…', seconds: 2}, {key: 'describe', en: 'Describing the video…', zh: '正在描述视频…', seconds: 8},
               {key: 'camera', en: 'Looking at the camera movement…', zh: '正在看镜头运动…', seconds: 1}, ...(shapeVideo ? [{key: 'shape', en: 'Shaping it into a video prompt…', zh: '正在整理成视频提示词…', seconds: 10}] : [])]
            : [{key: 'describe', en: 'Describing the image…', zh: '正在描述图片…', seconds: 8}];
        // The job is under way: the box is read-only and dimmed, the key says Stop, Generate waits.
        const begin = () => {
            input.readOnly = true; input.dataset.reversing = 'true'; element.dataset.reversing = 'true'; bar.dataset.reversing = 'true';
            publishReverse({state: 'running', fraction: 0, text: ''});
        };
        const execute = async () => {
            if (disposed || cancelling) throw new Error('cancelled');
            let described, shaped = '', clock = null;
            try {
                const info = await readModel();
                if (disposed || cancelling) throw new Error('cancelled');
                // The consent card (model not installed) is asked while everything is still idle; the job starts when it is accepted.
                if (!info.ready) show('');
                // Declining the question is not a stop: nothing was started, so the line says the model is not enabled.
                if (!await installModel(info)) throw new Error(disposed || cancelling ? 'cancelled' : 'not_enabled');
                begin();
                clock = reverseClock(stages);
                const file = await source.upload();
                if (disposed || cancelling) throw new Error('cancelled');
                if (video) {
                    described = (await poll('reverse', {file, frames: 16, lines: [], language}, clock)).text;
                    if (shapeVideo) {
                        clock.set('', 'rewriting');
                        const scene = context();
                        shaped = (await poll('rewrite', {text: described, seconds: scene.seconds, media: []}, clock)).text;
                    }
                } else {
                    const answer = (await poll('ask', {questions: [{text: language === 'zh' ? REVERSE_PICTURE + ' Write the description in Chinese.' : REVERSE_PICTURE, images: [{file}]}], format: 'text', max_tokens: 400}, clock)).answers?.[0];
                    if (!answer || answer.error || !String(answer.text || '').trim()) throw new Error('invalid_output');
                    described = answer.text.trim();
                }
            } finally { clock?.stop(); }
            if (disposed || cancelling) throw new Error('cancelled');
            fillFrom(described, shaped);
            return true;
        };
        function fillFrom(described, shaped) {
            versions.adopt(described);
            if (shaped) {
                // The Original tab holds the readable description, the Enhanced tab the model's own format; Generate uses the latter.
                versions.value.useOriginal = false;
                const restored = restore(shaped), scene = context();
                versions.accept(versions.key(scene), scene, display(restored), restored);
            }
            write(versions.text());
            setText(input.value); save(); render();
            if (before.trim()) {
                show(t('Prompt filled in.', '已填入提示词。'), 'note'); undoKey.hidden = false; undoState = {before, snapshot};
                undoKey.onclick = () => { versions.value = snapshot; write(before); setText(input.value); save(); render(); show(''); };
                clearTimeout(undoTimer); undoTimer = setTimeout(() => { if (!undoKey.hidden) show(''); }, 10000);
            } else show('');
        }
        function write(text) {
            // Through the editing history, so Ctrl+Z brings the old text back; `silent` keeps the page's own bookkeeping out of it.
            silent = true;
            try {
                input.readOnly = false; input.focus({preventScroll: true}); input.select();
                if (!(globalThis.document?.execCommand?.('insertText', false, text) && input.value === text)) input.value = text;
            } finally { silent = false; }
        }
        running = Promise.resolve().then(execute).then(() => { publishReverse({state: 'done'}); return true; }).catch(error => {
            const message = error?.message;
            // A running task is no failure: the line says when it is available and goes by itself once nothing holds,
            // with no "Report a problem" (as the rewrite says it).
            const busy = message === 'busy', quiet = busy || message === 'cancelled' || message === 'not_enabled';
            if (busy) heldBack();
            show(reverseErrorText(error), quiet ? 'note' : 'error', null,
                reverseErrorText({message, ramBytes: error?.ramBytes, ramFree: error?.ramFree}), !busy);
            if (busy) busyNoteShown = true;
            publishReverse({state: quiet ? 'idle' : 'error', fraction: 0, noted: quiet});
            throw error;
        }).finally(() => { running = null; cancelling = false; install.hidden = true; input.readOnly = false; delete input.dataset.reversing; delete element.dataset.reversing; delete bar.dataset.reversing; render(); });
        render();
        return running;
    }
    toggle.onchange = () => {
        versions.value.enabled = toggle.checked;
        if (wordsShown) show('');
        if (!toggle.checked) { cancelJob().catch(() => {}); versions.select('original'); apply(); }
        else if (blockedWhy()) {
            // A setting: it turns on now, and the rewrite waits for the user once the queue is free.
            versions.value.useOriginal = false; save(); render();
            show(t('Enhancement is on; the prompt can be rewritten when the current queue finishes.', '提示词增强已打开，当前队列完成后可以增强。'), 'note');
        }
        else { void prestart.request(); versions.value.useOriginal = false; save(); render(); enhance().catch(() => {}); }
    };
    // Greyed while a task runs: a press sends nothing and says why on the line, which fades after a while.
    redo.onclick = () => {
        if (!blockedWhy()) return enhance().catch(() => {});
        const why = blockedWhy(true);
        show(why, 'note'); clearTimeout(noteTimer);
        noteTimer = setTimeout(() => { if (statusText.textContent === why) show(''); }, BLOCKED_NOTE_MS);
    };
    show(''); save(false); render();
    if (speech) checkWords();
    function useOriginal(error) {
        // A successful rewrite discarded after an edit is a draft notice, not a failure.
        const stale = error?.message === 'stale';
        if (!stale) console.warn('FreeVideo prompt rewrite failed; using the original prompt.', error?.message);
        versions.value.selected = 'original'; apply();
        show(t('Generated with the original prompt. {reason}', '已用原文生成。{reason}', { reason: stale ? errorText(error) : fallbackText(error) }), 'note');
    }
    return {element, chip, bar, reverse, refresh: () => { if (!disposed) render(); }, stop: () => cancelJob().catch(() => {}), get reversing() { return reverseState.state === 'running'; },
        onReverse(listener) { reverseListeners.add(listener); listener(reverseState); return () => reverseListeners.delete(listener); }, model: {read: readModel, download: downloadModel, subscribe(listener) {
        modelListeners.add(listener); listener(modelState);
        return () => modelListeners.delete(listener);
    }},
    // Seconds the next Generate spends rewriting first (timing.py on the server), 0 when it will not rewrite: enhancement
    // off, the original chosen, an empty prompt, a rewrite still current, the model not installed, or no estimate.
    // queued: the rewrite is made later by the queue's own worker, which the page's prestart does not warm.
    // A scene the rewrite cannot read (audio only, or a prompt encoded elsewhere: context() says so by throwing) is generated
    // from the original, as beforeGenerate does, so nothing is added.
    rewriteSeconds({queued = false} = {}) {
        if (!versions.value.enabled || versions.value.useOriginal || !versions.value.original.trim()) return 0;
        let scene;
        try { scene = context(); } catch { return 0; }
        if (versions.fresh(scene) || modelState.info?.ready !== true) return 0;
        const times = modelState.info?.rewrite_seconds;
        const seconds = !queued && modelState.prestart === 'ready' ? times?.prestarted : times?.cold;
        return Number.isFinite(seconds) && seconds > 0 ? seconds : 0;
    },
    // While a task runs, a request with enhancement on is not rewritten now: it carries what the rewrite reads (the prompt
    // as it is now, and the scene) and the control process rewrites it when its turn comes (queued_rewrite.py).
    // null when the rewrite is not needed or not possible that way; the request then goes as before.
    async queuedRewrite() {
        if (running || !blockedWhy() || !versions.value.enabled || versions.value.useOriginal) return null;
        const original = versions.value.original;
        // A scene the rewrite cannot read: the request goes as before, and beforeGenerate says why it uses the original.
        let scene;
        try { scene = context(); } catch { return null; }
        if (!original.trim() || versions.fresh(scene)) return null;
        const text = prepare(original);
        if ([...text].length > PROMPT_LIMIT) return null;
        const body = {text, ...await resolve(scene)};
        return {body, original};
    },
    noteQueued() {
        show(t('Added to the queue; the prompt is rewritten when this task\'s turn comes.', '已加入队列，轮到这个任务时会先增强提示词。'), 'note');
    },
    // The reason a queued rewrite could not be made, as the line after "Generated with the original prompt." says it.
    queuedFallback(code) {
        // The queue's own codes have no sentence of their own: the rewrite failed.
        const reason = ['rewrite_failed', 'unavailable', 'cancelled', 'not_rewritten', ''].includes(code ?? '') ? t('The rewrite failed.', '增强失败。') : fallbackText({message: code});
        return t('Generated with the original prompt. {reason}', '已用原文生成。{reason}', { reason });
    },
    async beforeGenerate() {
        if (running && downloadOnly) {
            // The download holds the engine the video needs: pause it (Retry resumes) instead of waiting for it.
            const request = running, downloading = consent ? '' : job;
            pausing = true;
            await cancelJob().catch(() => {});
            await request;
            await stopped(downloading);
            return;
        }
        if (running) {
            try { await running; }
            catch (error) {
                if (versions.value.enabled && !versions.value.useOriginal) {
                    // Generation does not start, so say why, as when no rewrite was running.
                    if (error?.message === 'cancelled' || cancelling || disposed) { if (!disposed) show(errorText({message: 'cancelled'})); return false; }
                    useOriginal(error); return;
                }
            }
        }
        // An untouched box generates the starter prompt as it is.
        if (!versions.value.enabled || versions.value.useOriginal || !versions.value.original.trim()) return;
        try { if (!versions.fresh(context())) await enhance(); }
        catch (error) {
            if (error?.message === 'cancelled' || cancelling || disposed) { show(errorText({message: 'cancelled'})); return false; }
            useOriginal(error);
        }
    }, sync(model = '') {
        // The box was filled from elsewhere (a reused prompt, the node on the canvas): a new scene, not an edit.
        if (input.value === versions.text() && !model) return;
        if (waiting) { waiting = false; show(''); }
        versions.adopt(input.value, model); replacing = false; save(); render();
        if (speech) checkWords();
    }, checkWords: () => { if (speech) checkWords(); }, dispose() {
        disposed = true; clearTimeout(busyTimer); clearTimeout(noteTimer); clearTimeout(wordsTimer); modelListeners.clear(); prestart.dispose(); cancelJob().catch(() => {}); input.removeEventListener('input', changed);
        input.removeEventListener('input', typedWords); input.removeEventListener('blur', checkWords);
        input.removeEventListener('beforeinput', replace);
        input.removeEventListener('focus', onFocus);
    }};
}

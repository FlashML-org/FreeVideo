// Dubbing lines through the generation bar: a stretch of speech chosen there shows its lines in place, each one
// editable; only the lines changed are dubbed again. The server (or a stand-in) recognises and dubs; this keeps what
// the user typed, the progress, the original/new choice for playback and the lines that did not fit.
import * as voice from './editor_voice_model.js';
import {isNetworkTypeError, connectionLostText} from './browser_extension.js';
import {issueButton, style as issueButtonStyle} from './issue_button.js';
import {pageRepair, repairAction, repairButton} from './repair_hint.js';
import {tip} from './editor_tips.js';

const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };

// What a failed run says: the lines the user typed are kept, whatever went wrong; the code never reaches the words.
export function failureCopy(error, t, recognising = false) {
    if (isNetworkTypeError(error)) return {text: connectionLostText(t), report: false};
    switch (error?.code) {
        case 'out_of_memory': return {report: true, text: t('Not enough memory to finish dubbing. The edited lines are kept. Redub.', '显存或内存不足，配音未完成，所改台词已保留。请重新配音。')};
        case 'storage_unavailable': return {report: false, text: t('Could not write to disk, so dubbing did not finish. The edited lines are kept. Check the free disk space, then redub.', '无法写入磁盘，配音未完成，所改台词已保留。请检查磁盘空间后重新配音。')};
        case 'no_speech_model': return {report: true, text: t('Speech recognition did not start, so the lines could not be recognized. Restart FreeVideo and try again; if it keeps failing, report the problem.', '语音识别未能启动，未能识别台词。请重启 FreeVideo 后重试；仍然失败时，请提交问题。')};
        case 'speech_language': return {report: false, text: t('The language of this part is not supported for dubbing yet.', '这一段的语言暂不支持配音。')};
        case 'voice_model_missing': return {report: false, text: t('The dubbing model is not fully installed. ', '配音模型未安装完整。') + t(...repairAction())};
        default:
            if (recognising) return {report: true, text: t('The lines could not be recognized. Select this part again.', '未能识别台词。请重新选中这一段再试。')};
            return {report: true, text: t('Dubbing did not finish. The edited lines are kept. Redub them to try again.', '配音未完成，所改台词已保留，请重新配音。')};
    }
}

export function createEditorVoice({state, store, t, onChange = () => {}, place = async () => {}, available = () => true, recheck = async () => true, playLine = () => {}, comparePlayback = () => {}}) {
    const sessions = new Map();
    let disposed = false, placing = false;
    const target = (selection = state.selection) => available() && state.record && voice.voiceTarget(state.record, selection);
    const keyOf = found => `${found.clipId}:${found.start}:${found.end}`;
    const session = (found = target()) => found ? sessions.get(keyOf(found)) || null : null;
    const emit = () => { if (!disposed) onChange(); };
    // The sound the voice of a stretch is read from: the clip's own, or the voice split from it.
    const voiceNow = found => {
        const tracks = state.record.tracks, own = tracks.find(track => track.clips.some(value => value.id === found.clipId));
        const clip = own?.clips.find(value => value.id === found.clipId);
        if (!clip) return null;
        const part = own.stem === 'dialogue' ? null : tracks.filter(track => track.stem === 'dialogue').flatMap(track => track.clips)
            .find(value => value.stem_of === clip.id && value.start <= clip.start && value.start + value.frames >= clip.start + clip.frames);
        const source = (part || clip).source;
        return source ? `${source.kind}:${source.id}` : null;
    };
    // Lines belong to the sound they were read from. Undo or redo can put another one there; when either of the two is a
    // changed voice, their words differ. Separating the sound changes no words.
    const dubbed = key => key.startsWith('generated:freevideo-voice/');
    const stale = current => {
        const now = voiceNow(current.found);
        return !!now && !!current.heard && now !== current.heard && (dubbed(now) || dubbed(current.heard));
    };

    // Sessions dropped with words typed and not yet dubbed, until another reading of the stretch takes the words.
    const carried = new Map();
    function drop(current) {
        clearCompare(current); sessions.delete(current.key);
        if (changed(current).length) carried.set(current.key, current);
    }
    function carry(before, current, pressed) {
        carried.delete(current.key);
        const edits = changed(before).map(line => ({start: line.start, end: line.end, text: textOf(before, line), short: before.shortened.get(line.id)}));
        const taken = current.phase === 'ready' ? voice.carryOver(edits, current.lines, pressed) : null;
        if (!taken) {
            // Some words have no line in this reading: the panel stays as it was, words and all. Redub asks again, and
            // then has a line for them unless the reading has none, which it says.
            Object.assign(before, {phase: 'ready', sources: null, tried: voiceNow(before.found), revision: state.record.revision, notice: pressed ? 'nolines' : null, lost: false});
            sessions.set(current.key, before); return before;
        }
        if (taken.moved) current.notice = 'moved';
        current.lost = taken.lost;
        for (const [id, edit] of taken.placed) {
            current.texts.set(id, edit.text);
            if (current.lines.find(line => line.id === id).silent) current.silenced.add(id);
            if (edit.short && !edit.short.busy) current.shortened.set(id, edit.short);
        }
        return current;
    }

    // Recognition starts by itself when a stretch of speech is chosen.
    async function open(found = target(), pressed = false) {
        if (!found) return null;
        const key = keyOf(found);
        let current = sessions.get(key);
        if (current && current.phase !== 'error') return current;
        current = {key, found, phase: 'finding', lines: [], texts: new Map(), results: new Map(), shortened: new Map(), silenced: new Set(), compare: 'new',
            active: null, index: 0, count: 0, remaining: null, failed: 0, revision: state.record.revision, heard: voiceNow(found)};
        sessions.set(key, current); emit();
        try {
            const result = await store.lines({found, revision: current.revision});
            if (disposed || sessions.get(key) !== current) return current;
            current.phase = result.speech && result.lines.length ? 'ready' : 'none';
            current.lines = result.lines; current.separated = result.separated; current.recognition = result.recognition;
            current.rate = new Map(result.lines.map(line => [line.id, line.rate]));
            if (carried.has(key)) current = carry(carried.get(key), current, pressed);
        } catch (value) {
            // A failed recognition says why in the panel; choosing the stretch again asks again.
            // A model that went missing after the check: the download row comes back and recognition starts again once it is there.
            if (value?.code === 'no_speech_model' && !disposed && sessions.get(key) === current && !(await recheck().catch(() => true))) {
                sessions.delete(key); emit(); return null;
            }
            // Cancelled: nothing to say, so the panel goes; choosing the stretch again asks again.
            if (value?.code === 'cancelled') { if (sessions.get(key) === current) sessions.delete(key); emit(); return null; }
            current.phase = 'error'; current.error = value; current.failure = value;
            if (!disposed) onChange(); return current;
        }
        emit(); return current;
    }
    const failedCount = current => [...current.results.values()].filter(value => value.state === 'failed').length;
    // A line already silenced by the last run stays as it is until words are written into it again.
    const textOf = (current, line) => current.texts.get(line.id) ?? line.text;
    const changed = current => voice.changedLines(current.lines, current.texts).filter(line => !(current.silenced.has(line.id) && voice.isBlank(textOf(current, line))));
    // A line silenced before this stretch was last looked at has no row; it still goes with the others, unchanged.
    const shown = current => current.lines.filter(line => !line.silent || current.silenced.has(line.id));
    function edit(id, text, current = session()) {
        if (!current || current.phase === 'dubbing') return;
        // What the last run said about this line no longer fits its new words.
        current.texts.set(id, text); current.results.delete(id); current.failed = failedCount(current); current.failure = null; emit();
    }
    async function redub(current = session()) {
        if (!current || current.phase === 'dubbing' || current.phase === 'finding') return null;
        // The sound is another one now (it changed during the last run, or another stretch of the clip was dubbed since):
        // the lines are read again. Words that all found their own line are dubbed by this same press; moved ones, and
        // an emptied line that is not there to silence, wait to be checked.
        if (stale(current)) {
            drop(current);
            const next = await open(current.found, true);
            if (disposed || next === current || next?.phase !== 'ready' || next.notice === 'moved' || next.lost || !changed(next).length) return null;
            return redub(next);
        }
        const lines = changed(current);
        current.phase = 'dubbing'; current.index = 0; current.count = lines.length; current.remaining = null; current.failed = 0; current.results = new Map(); current.notice = null; current.lost = false; current.failure = null; emit();
        try {
            const send = () => store.replace({found: current.found, revision: current.revision, recognition: current.recognition,
                lines: current.lines.map(line => ({id: line.id, start: line.start, end: line.end, original_text: line.text,
                    text: current.silenced.has(line.id) && voice.isBlank(textOf(current, line)) ? line.text : textOf(current, line)})),
                progress: info => { current.index = info.index; current.count = info.count || current.count; current.active = info.line || null; current.remaining = info.remaining_seconds ?? current.remaining; emit(); }});
            let result;
            try { result = await send(); } catch (value) {
                // The service no longer keeps the recognition (restart, age): recognise the same stretch again and put the typed words back by line id.
                // Any other refusal (the words themselves) is told as it is: asking again would be refused the same way.
                if (!voice.recognitionLost(value)) throw value;
                const again = await store.lines({found: current.found, revision: current.revision});
                const ids = new Set(again.lines.map(line => line.id));
                if (again.lines.length !== current.lines.length || current.lines.some(line => !ids.has(line.id))) throw value;
                current.lines = again.lines; current.recognition = again.recognition;
                result = await send();
            }
            if (disposed) return result;
            // The service did not put anything into the project: every line was too long, or the stretch was edited meanwhile.
            if (result?.placed === false && (result.reason || !result.apply)) {
                current.results = voice.lineResults(result); current.failed = result.failed || 0; current.phase = 'ready'; current.active = null; current.sources = null;
                current.notice = result.reason === 'project_changed' ? 'changed' : null; current.revision = state.record.revision;
                emit(); return result;
            }
            current.notice = null; current.failure = null;
            placing = true;
            try { current.voiceClip = (await place(result))?.voiceClip || current.found.clipId; } finally { placing = false; }
            current.heard = voiceNow(current.found);
            current.results = voice.lineResults(result); current.failed = result.failed || 0; current.sources = result.sources;
            // The next change is of the new sound, whose lines the service knows under a recognition of their own.
            current.recognition = result.recognition || current.recognition;
            // A silenced line keeps the words it was recognised with (the service needs them to tell the line apart); the page remembers it is silent.
            for (const line of current.lines) {
                const done = current.results.get(line.id);
                if (done?.state !== 'placed') continue;
                if (done.silent) current.silenced.add(line.id); else { current.silenced.delete(line.id); line.text = textOf(current, line); line.silent = false; }
            }
            current.compare = 'new'; current.active = null; current.phase = 'done'; current.revision = state.record.revision;
            emit(); return result;
        } catch (value) {
            current.phase = 'ready'; current.active = null; current.error = value;
            // Said once, in the panel beside the lines: no pop-up, no second copy in the bar.
            current.failure = value?.code === 'cancelled' ? null : value; emit();
            return null;
        }
    }
    function cancel(current = session()) { if (current?.phase === 'dubbing') { current.failure = null; store.cancel?.(); } }
    function setCompare(value, current = session()) { if (!current?.sources) return; current.compare = value; comparePlayback(current.voiceClip || current.found.clipId, value === 'original' ? current.sources.original : null); emit(); }
    // The model's rewrite of a line that did not fit; the original wording stays beside it until the user lets go of it.
    async function shorten(id, current = session()) {
        const line = current?.lines.find(value => value.id === id), result = current?.results.get(id);
        if (!line || current.phase === 'dubbing' || current.shortened.get(id)?.busy) return;
        const entry = {busy: true, original: current.texts.get(id) ?? line.text}; current.shortened.set(id, entry); current.failure = null; emit();
        try {
            const out = await store.shorten({line: {id, text: entry.original, seconds: result?.seconds}, target_seconds: Math.max(.1, (line.end - line.start))});
            entry.busy = false; current.texts.set(id, out.text);
        } catch (value) { current.shortened.delete(id); if (value?.code === 'shorten_unavailable') current.noShorten = true; }
        emit();
    }
    function restore(id, current = session()) {
        const entry = current?.shortened.get(id); if (!entry || entry.busy || current.phase === 'dubbing') return;
        current.texts.set(id, entry.original); current.shortened.delete(id); current.failure = null; emit();
    }
    // Undo takes the new sound out again; the lines then are the old ones.
    const stillPlaced = current => {
        const clip = state.record.tracks.flatMap(track => track.clips).find(value => value.id === (current.voiceClip || current.found.clipId));
        return !!clip && `generated:${clip.source?.id}` === String(current.sources?.new);
    };
    // The original is only heard while its stretch stays chosen; a changed project (undo included) makes the lines stale.
    function clearCompare(current) { if (current.compare === 'original') { current.compare = 'new'; comparePlayback(current.voiceClip || current.found.clipId, null); } }
    const unsubscribe = state.subscribe(event => {
        const type = event.type ?? event;
        const here = target() ? keyOf(target()) : null;
        for (const [key, current] of [...sessions]) {
            if (key !== here) clearCompare(current);
            if (type !== 'record' || placing) continue;
            const now = voiceNow(current.found);
            if (now === current.heard) { current.tried = null; if (current.notice === 'nolines') current.notice = null; }
            if ((current.phase === 'done' && !stillPlaced(current)) || (current.phase !== 'dubbing' && stale(current) && now !== current.tried)) drop(current);
        }
        if (type === 'selection' || type === 'record') { const found = target(); if (found) open(found); emit(); }
    });
    // The entry appears once the engine says it can dub; a stretch already chosen is looked at then.
    function refresh() { const found = target(); if (found) open(found); emit(); }
    return {refresh, target, session, open, edit, redub, cancel, setCompare, shorten, restore, playLine, shown,
        dispose() { for (const current of sessions.values()) clearCompare(current); disposed = true; unsubscribe(); sessions.clear(); carried.clear(); }, changed};
}

// The lines in the bar: a row each, time on the left, the words themselves to edit.
export function createVoicePanel(host, controller, {t}) {
    const link = el('link'); link.rel = 'stylesheet'; link.href = new URL('./editor_voice.css', import.meta.url).href; document.head.append(link);
    const element = el('div', 'fv-ed-voice'), top = el('div', 'fv-ed-voice-top'), voiceName = el('span', 'fv-ed-voice-name', t('Lines', '台词'));
    const compare = el('div', 'fv-ed-voice-compare'); compare.setAttribute('role', 'group');
    const choices = [['original', t('Original', '原声')], ['new', t('New', '新声')]].map(([value, label]) => {
        const button = el('button', null, label); button.type = 'button'; button.dataset.value = value;
        button.onclick = () => controller.setCompare(value); compare.append(button); return button;
    });
    const list = el('div', 'fv-ed-voice-lines'), note = el('div', 'fv-ed-voice-note'); note.setAttribute('role', 'status');
    // Above the lines: it asks for them to be read before the next run.
    const moved = el('div', 'fv-ed-voice-moved', t('Some edited words were moved to the nearest line. Check them, then redub.', '部分改过的文字已移到时间最近的台词行，请核对后重新配音。')); moved.setAttribute('role', 'status'); moved.hidden = true;
    const lost = el('div', 'fv-ed-voice-lost', t('A line you emptied before was not found this time, so that part will not be silenced. Check the lines, then redub.', '之前清空的一句台词这次没有识别到，那一处不会静音。请核对台词后再重新配音。')); lost.setAttribute('role', 'status'); lost.hidden = true;
    top.append(voiceName, compare); element.append(top, moved, lost, list, note); element.hidden = true; host.append(element);
    const rows = new Map();
    function row(line) {
        let entry = rows.get(line.id); if (entry) return entry;
        const wrap = el('div', 'fv-ed-voice-line'), main = el('div', 'fv-ed-voice-main'), time = el('button', 'fv-ed-voice-time', voice.clockText(line.start)),
            text = el('textarea', 'fv-ed-voice-text'), mark = el('span', 'fv-ed-voice-mark'), extra = el('div', 'fv-ed-voice-extra');
        time.type = 'button'; time.setAttribute('aria-label', t('Play this line', '播放这一句')); tip(time, {name: t('Play this line', '播放这一句'), use: t('Hear the line where it is in the edit', '在剪辑里试听这一句')});
        text.rows = 1; text.value = line.text; text.setAttribute('aria-label', t('Line', '台词'));
        time.onclick = () => controller.playLine(line); text.oninput = () => { grow(text); controller.edit(line.id, text.value); };
        text.onkeydown = event => { if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) event.preventDefault(); };
        main.append(mark, time, text); wrap.append(main, extra); entry = {wrap, text, time, mark, extra}; rows.set(line.id, entry); return entry;
    }
    // The box is border-box: the border is added to what the words need. Measured again when the bar's width or its style sheet changes.
    const grow = area => { area.style.height = '0px'; area.style.height = (area.scrollHeight + area.offsetHeight - area.clientHeight) + 'px'; };
    const regrow = () => { if (!element.hidden) list.querySelectorAll('textarea').forEach(grow); };
    let seen = 0;
    const observer = typeof ResizeObserver === 'function' ? new ResizeObserver(() => { if (list.clientWidth !== seen) { seen = list.clientWidth; regrow(); } }) : null;
    observer?.observe(list);
    link.onload = regrow;
    function update() {
        const found = controller.target(), current = found && controller.session(found);
        element.hidden = !found || !current;
        if (current && ['ready', 'done', 'dubbing'].includes(current.phase)) list.dataset.tourId = 'voice-lines'; else delete list.dataset.tourId;
        if (element.hidden) return;
        const dubbing = current.phase === 'dubbing', ready = ['ready', 'done', 'dubbing'].includes(current.phase);
        compare.hidden = !current.sources;
        for (const button of choices) button.setAttribute('aria-pressed', String(button.dataset.value === current.compare));
        voiceName.hidden = !ready; top.hidden = !ready && compare.hidden;
        moved.hidden = current.notice !== 'moved' || current.phase !== 'ready';
        lost.hidden = !current.lost || current.phase !== 'ready';
        const failure = current.failure && failureCopy(current.failure, t, current.phase === 'error');
        note.replaceChildren();
        if (failure) {
            note.append(failure.text);
            // A hint that names the page settings opens them; the button looks like the report button beside notes.
            if (pageRepair(failure.text)) { issueButtonStyle(); note.append(repairButton(t, {className: 'fv-issue-button'})); }
            if (failure.report) note.append(issueButton(t, () => ({where: ['Editor generation', '剪辑器生成'], message: failure.text + (current.failure?.detail ? `\n${current.failure.detail}` : ''), kind: current.failure?.code || null})));
        } else note.textContent = current.notice === 'changed' ? t('This part changed during dubbing, so the new voice was not placed. Redub it.', '这一段在配音期间有改动，新声未放入。请重新配音。') : current.phase === 'none' || current.notice === 'nolines' ? t('No lines were found in this part.', '这一段没有识别到台词。') : current.phase === 'done' && current.failed ? voice.failedText(current.failed, t) : '';
        note.hidden = !note.textContent;
        if (current.phase === 'finding') {
            list.replaceChildren(...[0, 1, 2].map(() => el('div', 'fv-ed-voice-placeholder'))); rows.clear(); return;
        }
        if (!ready) { list.replaceChildren(); rows.clear(); return; }
        const changedIds = new Set(controller.changed(current).map(line => line.id));
        // Taking the rows out and putting them back would drop the cursor from the line it stands in.
        const held = list.contains(document.activeElement) ? document.activeElement : null;
        list.replaceChildren(...controller.shown(current).map(line => {
            const entry = row(line), result = current.results.get(line.id), short = current.shortened.get(line.id);
            const value = current.texts.get(line.id) ?? line.text;
            if (entry.text.value !== value) { entry.text.value = value; }
            entry.text.disabled = dubbing; entry.text.readOnly = dubbing;
            entry.wrap.dataset.changed = String(changedIds.has(line.id)); entry.wrap.dataset.active = String(current.active === line.id); entry.wrap.dataset.failed = String(result?.state === 'failed'); entry.wrap.dataset.silent = String(voice.isBlank(value) && (changedIds.has(line.id) || current.silenced.has(line.id)));
            const extra = [];
            if (short?.busy) extra.push(el('span', 'fv-ed-voice-shortening', t('Shortening', '正在改短')));
            else if (short) {
                const old = el('s', 'fv-ed-voice-old', short.original), undo = el('button', 'fv-ed-voice-link', t('Restore line', '恢复原句')); undo.type = 'button';
                undo.onclick = () => controller.restore(line.id); extra.push(old, undo);
            } else if (result?.state === 'kept' && result.overrun > 0) {
                const over = el('span', 'fv-ed-voice-over', voice.overrunText(result.overrun, t, !current.noShorten));
                extra.push(over);
                if (!current.noShorten) {
                    const cut = el('button', 'fv-ed-voice-link', t('Shorten this line', '改短这句')); cut.type = 'button';
                    cut.onclick = () => controller.shorten(line.id); extra.push(cut);
                }
            } else if (voice.isBlank(value) && current.silenced.has(line.id)) {
                extra.push(el('span', 'fv-ed-voice-silent', t('No words in this line. Its original voice has been removed and this part is silent. Choose Original to hear it again.', '这句没有台词，原声已去掉，该段现为静音。选择“原声”可重新听到。')));
            } else if (voice.isBlank(value) && changedIds.has(line.id)) {
                extra.push(el('span', 'fv-ed-voice-silent', t('No words in this line. After dubbing, its original voice is removed and this part is silent.', '这句没有台词。配音后将去掉这里的原声，该段保持静音。')));
            } else if (result?.state === 'placed' && result.short) extra.push(el('span', 'fv-ed-voice-short', t('Shorter than the original, with a pause after it', '比原句短，句尾留有空白')));
            entry.extra.replaceChildren(...extra); entry.extra.hidden = !extra.length; entry.extra.dataset.silent = String(extra.some(item => item.classList?.contains('fv-ed-voice-silent')));
            return entry.wrap;
        }));
        if (held?.isConnected && document.activeElement !== held) held.focus({preventScroll: true});
        regrow();
        // A result that kept the original voice scrolls to its first line that did not fit; the list may hide it.
        const over = current.lines.find(line => current.results.get(line.id)?.state === 'kept' && current.results.get(line.id).overrun > 0);
        if (current.scrollOver !== current.results && over) { current.scrollOver = current.results; rows.get(over.id)?.wrap.scrollIntoView({block: 'nearest'}); }
    }
    return {element, update, dispose() { observer?.disconnect(); element.remove(); link.remove(); }};
}

// Recording from the microphone onto a sound track. A small bar above the tracks holds the microphone choice, the level,
// and the start/stop button; the take is saved as a WAV and placed like any imported sound, never over what is already there.
import {registerMenuItem} from './editor_menu.js';
import {skinSelect} from './fv_select.js';
import {COUNTDOWN_SECONDS, elapsedText, deviceName, recordable, recordRange, landingTrack, replacesTake, secondsOf, takeName, level, mixdown, encodeWav, takeLedger} from './editor_record_model.js';
import {tip} from './editor_tips.js';
import {holdShortWordsIn} from './i18n.js';
const el = (tag, cls, text) => { const node = document.createElement(tag); if (cls) node.className = cls; if (text != null) node.textContent = text; return node; };
let styled = false;
function styles() {
    if (styled) return; styled = true;
    const link = el('link'); link.rel = 'stylesheet'; link.href = new URL('./editor_record.css', import.meta.url).href; document.head.append(link);
}
const MIC_PATH = 'M8 1.5a2.5 2.5 0 0 0-2.5 2.5v4a2.5 2.5 0 0 0 5 0V4A2.5 2.5 0 0 0 8 1.5M3.5 7.5a4.5 4.5 0 0 0 9 0M8 12v2.5M5.5 14.5h5';

export function createEditorRecord({state, player, library, t, error = () => {}, notify = () => {}, changed = () => {}, bar: host, button: toolbarButton}) {
    styles();
    const bar = el('div', 'fv-ed-record'); bar.hidden = true; bar.setAttribute('role', 'group'); bar.setAttribute('aria-label', t('Record', '录音'));
    const devices = el('select', 'fv-ed-record-device'); devices.setAttribute('aria-label', t('Microphone', '麦克风')); devices.hidden = true;
    const meter = el('div', 'fv-ed-record-meter'), fill = el('div', 'fv-ed-record-level'); meter.append(fill); meter.setAttribute('aria-hidden', 'true');
    const main = el('button', 'fv-ed-record-main', t('Start recording', '开始录音')); main.type = 'button';
    const note = el('span', 'fv-ed-record-note'); note.setAttribute('role', 'status');
    const close = el('button', 'fv-ed-record-close', '×'); close.type = 'button'; close.setAttribute('aria-label', t('Close', '关闭'));
    const side = el('div', 'fv-ed-record-side'), center = el('div', 'fv-ed-record-center');
    side.append(skinSelect(devices)); center.append(main, meter, note); bar.append(side, center, close);
    // The editor's row for this bar is as tall as what the bar shows: a line on a row of its own makes it taller (editor.css
    // --fv-ed-generation-row, set from --fv-ed-record-h while the bar is open in editor_record.css).
    const fit = () => {
        const editor = bar.closest('.fv-editor');
        if (!editor) return;
        if (bar.hidden) { editor.style.removeProperty('--fv-ed-record-h'); return; }
        const top = bar.getBoundingClientRect().top, parts = [side.firstElementChild, main, meter, note].filter(part => part?.getClientRects().length);
        const bottom = Math.max(top, ...parts.map(part => part.getBoundingClientRect().bottom));
        editor.style.setProperty('--fv-ed-record-h', `${Math.ceil(bottom - top + parseFloat(getComputedStyle(bar).paddingBottom || '0') + 1)}px`);
    };
    const resize = typeof ResizeObserver === 'function' ? new ResizeObserver(() => fit()) : null;
    resize?.observe(bar); resize?.observe(note);
    tip(close, {name: t('Close recorder', '关闭录音条'), use: t('Fold the record bar away', '收起录音条'), key: 'Esc'});
    tip(devices, {name: t('Microphone', '麦克风'), use: t('Choose which microphone records', '选择用哪个麦克风录音')});

    // Recording is under way from the bar opening until it closes, and while a take it made is being placed; the timeline
    // shows the empty recording track meanwhile and hears of each change.
    let placing = false, active = false;
    const tell = () => { if (active !== (!bar.hidden || placing)) { active = !active; changed(active); } };
    let phase = 'idle', denied = false, stream = null, recorder = null, chunks = [], context = null, frame = null, timers = [], disposed = false, session = 0, ticker = null, listening = null, startedAt = 0;
    // Why the microphone did not open last time (failureKind), and whether the one chosen before was gone and the system default opened instead.
    let failure = null, switched = false;
    // Takes this view has made or replaced; the editor deletes the ones no part uses once the edit's history is gone.
    const takes = takeLedger();
    const clear = () => { timers.forEach(clearTimeout); timers = []; clearInterval(ticker); ticker = null; };
    // The level moves only while the bar is open: the microphone is listened to from opening until closing, and the take reuses that stream.
    const release = () => {
        cancelAnimationFrame(frame); frame = null; listening = null;
        stream?.getTracks().forEach(track => track.stop()); stream = null; context?.close().catch(() => {}); context = null; fill.style.transform = 'scaleX(0)';
    };
    // One request at a time: a quick second choice of microphone waits for the first, then replaces its stream.
    let queue = Promise.resolve();
    const listen = () => queue = queue.then(listening_);
    async function listening_() {
        failure = null; switched = false;
        if (disposed || bar.hidden) return false;
        if (stream && listening === devices.value) return true;
        release();
        const mine = session, wanted = devices.value;
        try {
            let next;
            try { next = await media().getUserMedia({audio: wanted ? {deviceId: {exact: wanted}} : true}); }
            catch (error) {
                // The microphone chosen before is unplugged: the system default once, and the line says so.
                if (!wanted || failureKind(error) !== 'none') throw error;
                next = await media().getUserMedia({audio: true}); switched = true;
            }
            if (mine !== session || disposed || bar.hidden) { next.getTracks().forEach(track => track.stop()); return false; }
            stream = next; context = new AudioContext();
            listening = switched ? next.getAudioTracks()[0]?.getSettings?.().deviceId || '' : wanted;
            const analyser = context.createAnalyser(); analyser.fftSize = 1024;
            context.createMediaStreamSource(stream).connect(analyser);
            const block = new Float32Array(analyser.fftSize);
            const loop = () => { analyser.getFloatTimeDomainData(block); fill.style.transform = `scaleX(${level(block)})`; frame = requestAnimationFrame(loop); };
            loop(); return true;
        } catch (error) { failure = failureKind(error); return false; }
    }
    function paint() {
        main.textContent = phase === 'idle' ? t('Start recording', '开始录音') : t('Stop', '停止');
        main.disabled = denied && phase === 'idle'; meter.hidden = main.disabled; devices.disabled = phase !== 'idle';
        bar.dataset.phase = phase;
        toolbarButton?.setAttribute('aria-pressed', String(!bar.hidden));
        fit();
        tell();
    }
    // A failure to open the microphone is said in the error style; every other line in the plain one. In Russian and
    // Ukrainian a short word stays on the line of the word after it.
    const say = (text, tone = '') => { note.textContent = text; holdShortWordsIn(note); if (tone) note.dataset.tone = tone; else delete note.dataset.tone; fit(); };
    // No microphone at all, one another program holds, or access refused: each says what to do about it.
    const denial = () => {
        denied = true;
        say(failure === 'none' ? t('No microphone was found. Connect one, then choose "Record" again.', '未检测到麦克风。请连接麦克风后，再点一次“录音”。')
            : failure === 'busy' ? t('Another program is using the microphone. Close that program, then choose "Record" again.', '有其他程序正在使用麦克风。请关闭该程序，再点一次“录音”。')
            : t('Microphone access was not granted. Allow it in the browser, then choose "Record" again.', '未获得麦克风权限。请在浏览器里允许，再点一次“录音”。'), 'error');
        paint();
    };
    const media = () => globalThis.navigator?.mediaDevices;
    // getUserMedia's refusals by what the person can do about them.
    const failureKind = error => ['NotFoundError', 'OverconstrainedError', 'DevicesNotFoundError'].includes(error?.name) ? 'none'
        : ['NotReadableError', 'AbortError', 'TrackStartError'].includes(error?.name) ? 'busy' : 'denied';

    const audioInputs = async () => (await media().enumerateDevices()).filter(device => device.kind === 'audioinput');
    // Chrome lists the default and communications choices again under the real device's name: they are left out when a real one exists.
    const choices = all => { const real = all.filter(device => !['default', 'communications'].includes(device.deviceId)); return real.length ? real : all.slice(0, 1); };
    const list = inputs => {
        devices.replaceChildren(...inputs.map((device, index) => { const option = el('option', null, deviceName(device.label, index + 1, t)); option.value = device.deviceId; return option; }));
        devices.hidden = inputs.length < 2;
    };
    // Opening the bar asks for the microphone once, so the choice of devices can carry their names.
    async function probe() {
        const mine = ++session, tried = devices.value;
        try {
            if (!media()?.getUserMedia) throw new Error('unavailable');
            if (!await listen()) throw new Error('denied');
            if (mine !== session || disposed) return;
            denied = false; say('');
            const replaced = switched;
            const all = await audioInputs(), inputs = choices(all);
            // The microphone the stream was opened on, when one was chosen before (the bar opened again): it stays shown and listened to.
            const opened = stream && listening && inputs.some(device => device.deviceId === listening) ? listening : null;
            list(inputs);
            if (opened) devices.value = opened;
            else {
                // The stream was opened on the system default: show the real device behind it, or open the one shown when none is known.
                const behind = all.find(device => device.deviceId === 'default' && device.groupId);
                const match = behind && inputs.find(device => device.groupId === behind.groupId);
                if (match) devices.value = match.deviceId;
                if (stream) listening = match || inputs.length < 2 ? devices.value : null;
                if (stream && listening === null) await listen();
            }
            const name = devices.selectedOptions[0]?.textContent;
            if (replaced && name) say(t('The microphone chosen before is not connected. "{name}" is used instead.', '之前选的麦克风未连接，已改用“{name}”。', {name}));
            paint();
        } catch {
            if (mine !== session || disposed) return;
            // Another program holds this microphone: the list stays and shows the one that failed, so choosing another one
            // is a change (the system default's real device when none was chosen).
            if (failure === 'busy') try {
                const all = await audioInputs();
                if (mine !== session || disposed) return;
                const inputs = choices(all), behind = all.find(device => device.deviceId === 'default' && device.groupId);
                list(inputs);
                const failed = inputs.some(device => device.deviceId === tried) ? tried : behind && inputs.find(device => device.groupId === behind.groupId)?.deviceId;
                if (failed) devices.value = failed;
            } catch { /* the line still says what happened */ }
            if (mine === session && !disposed) denial();
        }
    }
    function open() {
        if (disposed || !bar.hidden) return;
        bar.hidden = false; denied = false; leaving = false; say(''); paint(); probe();
    }
    // Closing the bar mid-take keeps what was recorded: it lands on the track as a stop would, and one undo takes it back.
    // A take that ends up empty still closes the bar it was asked to close, so the microphone goes in every case.
    let leaving = false;
    function hide() {
        if (phase === 'recording') { leaving = true; stop(); return; }
        if (phase === 'saving') { leaving = true; return; }
        if (phase !== 'idle') abort();
        session++; bar.hidden = true; release(); paint();
    }
    function abort() {
        clear(); if (recorder && recorder.state !== 'inactive') { recorder.ondataavailable = recorder.onstop = null; try { recorder.stop(); } catch { /* already stopped */ } }
        recorder = null; chunks = []; player.silenceOriginal?.(false); player.pause?.(); phase = 'idle'; say(''); paint();
    }

    async function begin() {
        if (phase !== 'idle' || denied) return;
        const selection = state.selection, range = recordRange(selection, state.playhead);
        if (!landingTrack(state.record, selection, range.start, range.frames ?? 1)) {
            say(t('The Voice track is locked. Unlock it with the lock on its track head.', '录音轨已锁定。请点轨道头上的锁解锁。'), 'error'); return;
        }
        const mine = ++session;
        phase = 'counting'; paint();
        if (!await listen()) { if (mine === session) { phase = 'idle'; denial(); } return; }
        if (mine !== session || disposed) return;
        // The count runs before the take, so the speaker has a moment to get ready.
        let left = COUNTDOWN_SECONDS;
        const tick = () => {
            if (mine !== session) return;
            if (left > 0) { say(String(left--)); timers.push(setTimeout(tick, 1000)); } else go(range, mine, selection);
        };
        tick();
    }
    function go(range, mine, selection) {
        phase = 'recording'; paint(); startedAt = performance.now(); say(elapsedText(0));
        ticker = setInterval(() => say(elapsedText((performance.now() - startedAt) / 1000)), 250);
        recorder = new MediaRecorder(stream); chunks = [];
        recorder.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
        recorder.onstop = () => finish(range, mine, selection);
        state.seek(range.start); player.silenceOriginal?.(true);
        recorder.start(); player.play?.();
        if (range.frames) timers.push(setTimeout(stop, Math.ceil(secondsOf(range.frames) * 1000)));
    }
    function stop() {
        if (phase === 'counting') { abort(); return; }
        if (phase !== 'recording') return;
        clear(); phase = 'saving'; paint(); say(t('Saving…', '正在保存…'));
        player.pause?.(); player.silenceOriginal?.(false);
        if (recorder.state !== 'inactive') recorder.stop();
    }
    async function finish(range, mine, selection) {
        const blob = new Blob(chunks, {type: recorder?.mimeType || 'audio/webm'}); chunks = []; recorder = null;
        let file = null, frames = 0;
        try {
            const decoder = new AudioContext(), decoded = await decoder.decodeAudioData(await blob.arrayBuffer()); decoder.close().catch(() => {});
            const limit = range.frames ? Math.round(secondsOf(range.frames) * decoded.sampleRate) : Infinity;
            const samples = mixdown(Array.from({length: decoded.numberOfChannels}, (_, index) => decoded.getChannelData(index)), limit);
            frames = Math.min(range.frames ?? Infinity, Math.ceil(samples.length / decoded.sampleRate * 24));
            if (samples.length) file = new File([encodeWav(samples, decoded.sampleRate)], takeName(new Date(), t), {type: 'audio/wav'});
        } catch (value) { error(value); }
        if (disposed || mine !== session) return;
        phase = 'idle'; say(''); paint();
        const asked = leaving; leaving = false;
        if (!file) { notify(t('Nothing was recorded', '没有录到声音')); if (asked) { bar.hidden = true; release(); paint(); } return; }
        placing = true; bar.hidden = true; release(); paint();
        const before = new Set(state.record.tracks.flatMap(item => item.clips.map(clip => clip.id)));
        const track = landingTrack(state.record, selection, range.start, frames) ?? undefined, replace = track === 'a3' && replacesTake(state.record, range.start, frames);
        if (replace) takes.covering(state.record, range.start, frames);
        try { await library.importFiles([file], {at: range.start, track, replace: track === 'a3'}); } finally { placing = false; tell(); }
        takes.landed(state.record, before);
        land(before);
        if (replace) notify(t('Replaced the earlier recording in this range.', '已替换这一段原有的录音。'));
    }
    // The clip just placed settles in with a short highlight, so the eye follows the take from the bar to the track.
    function land(before) {
        const until = performance.now() + 15000, fresh = () => state.record.tracks.flatMap(item => item.clips).filter(clip => !before.has(clip.id)).map(clip => clip.id);
        let shown = 0;
        // The timeline redraws on its own schedule, so the mark is put on each frame until the highlight has run.
        const mark = () => {
            const nodes = fresh().flatMap(id => [...document.querySelectorAll(`.fv-ed-clip[data-clip="${CSS.escape(id)}"]`)]);
            if (nodes.length && !shown) shown = performance.now();
            for (const node of nodes) node.dataset.landed = 'true';
            if (performance.now() < (shown ? shown + 1400 : until)) requestAnimationFrame(mark);
            else for (const node of document.querySelectorAll('.fv-ed-clip[data-landed]')) delete node.dataset.landed;
        };
        requestAnimationFrame(mark);
    }
    // R starts and stops while the bar is open; Esc keeps a take in progress (or cancels the countdown), then closes the bar.
    const typing = target => target?.closest?.('input, textarea, [contenteditable=true]');
    // Called by the editor's key router; true when the key was taken.
    function keys(event) {
        if (event.type !== 'keydown' || bar.hidden || event.isComposing || event.ctrlKey || event.metaKey || event.altKey || typing(event.target)) return false;
        const key = event.key.toLowerCase();
        if (key === 'escape') {
            event.preventDefault(); if (phase === 'counting') abort(); else hide(); return true;
        }
        if (key === 'r' && !event.target?.closest?.('select') && !event.repeat) { event.preventDefault(); main.onclick(); return true; }
        return false;
    }
    // A microphone that opens takes back a failure the one before it left (a greyed Start and its line).
    devices.onchange = () => { if (!bar.hidden && phase === 'idle') listen().then(ok => { if (ok && denied) { denied = false; say(''); paint(); } else if (!ok && failure) denial(); }); };
    main.onclick = () => phase === 'idle' ? begin() : stop();
    close.onclick = hide;
    if (toolbarButton) toolbarButton.onclick = () => bar.hidden ? open() : hide();

    // The menu entry sits on the sound tracks, where an empty spot or a stretch chosen can take a recording.
    const unregister = registerMenuItem({where: 'empty', group: 'sound', label: context => context.t('Record', '录音'),
        visible: context => !context.track || ['a1', 'a2'].includes(context.track), run: () => open()});
    const unsubscribe = state.subscribe(event => { if (event.type === 'selection' && toolbarButton) toolbarButton.disabled = !recordable(state.selection); });
    if (toolbarButton) toolbarButton.disabled = !recordable(state.selection);
    paint();
    return {element: bar, open, hide, keyboard: keys, unusedTakes: record => takes.unused(record), forgetTakes: ids => takes.forget(ids), get phase() { return phase; }, get active() { return active; }, dispose() { disposed = true; resize?.disconnect(); bar.closest('.fv-editor')?.style.removeProperty('--fv-ed-record-h'); unregister(); unsubscribe(); abort(); release(); bar.remove(); }};
}
export const RECORD_ICON = MIC_PATH;

import {agentGet, agentPost, agentSend} from './agent_session.js';
import {agentInterfaceEnabled} from './agent_connect.js';
import {issueButton} from './issue_button.js';
import { skin } from './glass/library.js';
import {userMessage} from './user_message.js';
import { holdFileName } from './media_upload.js';
import { holdShortWordsIn } from './i18n.js';
const CAST_ISSUE = ['Character library', '角色库'];

// The optional generator owns its UI and job lifecycle; keep its contract here.
async function mountGenerator(options) {
    try {
        const {mountCastGenerate, castGenerateSupported} = await import('./cast_generate.js');
        if (typeof mountCastGenerate !== 'function' || (castGenerateSupported && !castGenerateSupported())) return null;
        return await mountCastGenerate(options);
    } catch { return null; }
}

// A character's four views and their 1 x 4 sheet (cast_photo.js), from a photo, an uploaded picture or a description
// (options.source: 'photo' | 'image' | 'ai').
async function mountPhoto(options) {
    try {
        const {mountCastPhoto} = await import('./cast_photo.js');
        const {castGenerateSupported} = await import('./cast_generate.js');
        if (typeof mountCastPhoto !== 'function' || (castGenerateSupported && !castGenerateSupported())) return null;
        return mountCastPhoto(options);
    } catch { return null; }
}

const el = (tag, className, value) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (value !== undefined) node.textContent = value;
    return node;
};
const button = (className, label, action) => {
    const node = el('button', className, label); node.type = 'button'; node.onclick = action; return node;
};
const path = id => '/freevideo/agent/cast/' + encodeURIComponent(id);
// A row whose items wrap their words stands as a column (data-stack) where one word is wider than its item: on a
// narrow window and in languages with long words, no word is cut or broken. Measured again when the row's width changes.
// The lines a box's text takes (its text's own boxes, not those of what holds a word with the next one).
function lineCount(node) {
    const tops = [];
    const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    for (let text = walker.nextNode(); text; text = walker.nextNode()) {
        const range = document.createRange(); range.selectNodeContents(text);
        for (const rect of range.getClientRects()) if (rect.width > 0) tops.push(rect.top);
    }
    tops.sort((a, b) => a - b);
    return tops.reduce((count, top, i) => count + (i === 0 || top - tops[i - 1] > 4 ? 1 : 0), 0);
}
// Too narrow, besides a word wider than its item: an item of four lines or more, or a short word held with the next
// one (holdShortWordsIn) that has to break inside its piece. The row then stands as a column.
const tooNarrow = (node, most) => node.scrollWidth > node.clientWidth + 1 || (most && lineCount(node) > most)
    || [...node.querySelectorAll('.fv-keep')].some(piece => lineCount(piece) > 1);
function stackWhenTooWide(row, items, {most = 0} = {}) {
    const fit = () => {
        if (!row.isConnected) return;
        delete row.dataset.stack;
        if (items().some(node => node.offsetParent !== null && tooNarrow(node, most))) row.dataset.stack = 'true';
    };
    const observer = typeof ResizeObserver === 'function' ? new ResizeObserver(fit) : null;
    observer?.observe(row);
    return {fit, disconnect: () => observer?.disconnect()};
}

// kind 'setting' is the scene row: wide pictures, up to 3 per card, and no front picture.
// kind 'prop' is the props row: square pictures, one per card, and no front picture.
export function createCastLibrary({api, text, viewURL, uploadOne, onChange = () => {}, kind = 'character'}) {
    const prop = kind === 'prop', scene = kind === 'setting' || prop, SLOTS = prop ? 1 : scene ? 3 : 6;
    const word = (character, place, thing = place) => prop ? thing : scene ? place : character;
    if (!document.querySelector('link[data-freevideo-cast]')) {
        const css = el('link'); css.rel = 'stylesheet'; css.dataset.freevideoCast = '';
        css.href = new URL('./cast_library.css', import.meta.url).href; document.head.append(css);
    }
    let rows = [], unreadable = 0, mentioned = new Set(), disposed = false, request = 0, current = null, broadcasting = false;
    const subscribers = new Set();
    const element = el('div', 'fv-cast-library');
    // The row shows, and the page session is asked for, only once /freevideo/agent says the interface is on.
    let available = false; element.hidden = true;
    const probe = agentInterfaceEnabled(api).then(on => { available = on && !disposed; element.hidden = !available; return available; });
    element.dataset.kind = prop ? 'prop' : scene ? 'scene' : 'character';
    const heading = el('span', 'fv-cast-heading', word(text('Characters', '角色'), text('Scenes', '场景'), text('Props', '道具')));
    const avatars = el('div', 'fv-cast-avatars');
    const skipped = el('div', 'fv-cast-unreadable'); skipped.hidden = true;
    const add = button('fv-cast-add', '+', () => openDialog());
    add.setAttribute('aria-label', word(text('New character', '新建角色'), text('New scene', '新建场景'), text('New prop', '新建道具'))); add.dataset.tourId = 'cast-add';
    element.append(heading, avatars, add, skipped);

    // `voice`: the request carries a new voice. Unreadable media is then the voice unless the server names a picture
    // (/images/<n>/media); it names no field for an unreadable voice.
    async function value(response, {voice = false} = {}) {
        const data = await response.json().catch(() => null);
        if (!response.ok) {
            const media = data?.error?.code === 'invalid_media';
            const field = media ? data.error.details?.find(detail => typeof detail?.field === 'string')?.field : undefined;
            const sound = media && (field ? field.startsWith('/voice') : voice);
            const unreadable = media && (sound ? text('No sound could be read from this file. Choose audio or a video with sound.', '无法从这个文件读出声音。请换一个音频，或换一个有声音的视频。')
                : text('Could not read this image. Please choose another one.', '无法读取这张图片，请换一张。'));
            const error = new Error(unreadable || data?.error?.message || (typeof data?.error === 'string' && data.error)
                || data?.message || `HTTP ${response.status} ${response.statusText}`.trim());
            error.status = response.status;
            // Which picture it was, as /images/<n>/media of the request, or /voice.
            if (unreadable) error.field = sound ? '/voice' : field;
            throw error;
        }
        return data;
    }
    // The front picture always comes first: the @ popup and the edit dialog both rely on it.
    const get = async id => {
        const card = await value(await agentGet(api, path(id)));
        const images = card.images || [], front = images.find(image => image.label === 'front');
        return {...card, images: front ? [front, ...images.filter(image => image !== front)] : images};
    };
    function render() {
        avatars.replaceChildren(); 
        // The count covers every kind (a file that cannot be read does not say what it was), so only the first row shows it.
        const shown = kind === 'character' ? unreadable : 0;
        skipped.textContent = !(shown > 0) ? '' : shown === 1 ? text('1 item could not be read', '另有 1 项无法读取') : text('{count} items could not be read', '另有 {count} 项无法读取', { count: shown });
        skipped.hidden = !shown;
        for (const row of rows) {
            const avatar = button('fv-cast-avatar', '', () => openDialog(row.id));
            avatar.classList.toggle('fv-cast-mentioned', mentioned.has(row.id));
            avatar.title = row.name; avatar.setAttribute('aria-label', row.name);
            const image = row.thumbnail?.file ? el('img') : el('span', 'fv-cast-initial', row.name.slice(0, 1));
            if (row.thumbnail?.file) {
                // The thumbnail is the face close-up when the card has one, else the front: a face is shown whole and
                // centred on the face; only a full-length front is zoomed to its head.
                image.addEventListener('load', () => { image.dataset.shape = image.naturalHeight / Math.max(1, image.naturalWidth) > 1.5 ? 'body' : 'face'; }, {once: true});
                image.src = viewURL(row.thumbnail.file); image.alt = ''; image.loading = 'lazy';
            }
            avatar.append(image); avatars.append(avatar);
        }
    }
    async function refresh() {
        if (disposed || !await probe) return rows;
        const serial = ++request;
        const data = await value(await agentGet(api, `/freevideo/agent/cast?kind=${kind}&limit=10000`));
        if (!disposed && serial === request) {
            rows = data.cards; unreadable = Number.isSafeInteger(data.unreadable) && data.unreadable > 0 ? data.unreadable : 0;
            render(); onChange(rows);
            for (const fn of subscribers) fn(rows);
        }
        return rows;
    }
    const changed = () => {
        if (!broadcasting) refresh().catch(error => current?.message(userMessage(error, text, text('Could not refresh the list. Try again.', '未能刷新列表，请重试。'))));
    };
    async function saved() {
        broadcasting = true;
        try { window.dispatchEvent(new CustomEvent('freevideo-cast-changed')); }
        finally { broadcasting = false; }
        await refresh();
    }

    // preset: {file, onClose} for a new card from a picture of elsewhere (Save as character): the picture goes where a
    // dropped one would, and onClose runs once the dialog is gone, saved or not.
    function openDialog(id = null, preset = {}) {
        if (disposed || !available) return false;
        current?.close();
        let closed = false, loading = !!id, saving = false, revision, active = 'upload';
        // A character's views are made on three tabs: From a photo, Upload images (a new character: from one picture, in
        // its style; editing a character: the card's own pictures, by hand) and Generate with AI. Each maker owns its
        // Generate button in the button row; Save waits for its four views.
        const makers = {}, makerStates = {};
        const keyOf = tab => scene ? '' : tab === 'upload' ? (!id && makers.image ? 'image' : '') : makers[tab] ? tab : '';
        let moved = false;
        let generator = null, aiState = {busy: false, done: false}, deleteTimer = null, confirming = false, frontless = scene, beyond = [];
        // A scene or prop card keeps the LoRAs its chosen picture was made with: savedLoras are the card's own, pickedLoras
        // those of a picture chosen in this dialog; only a chosen picture changes what the card keeps.
        let savedLoras = [], pickedLoras = null;
        const slots = Array(SLOTS).fill(null), slotUI = [];
        skin(); const dialog = el('dialog', 'fv-cast-dialog'); dialog.dataset.kind = prop ? 'prop' : scene ? 'scene' : 'character';
        const top = el('div', 'fv-cast-top');
        const title = el('h2', '', id ? word(text('Edit character', '编辑角色'), text('Edit scene', '编辑场景'), text('Edit prop', '编辑道具')) : word(text('New character', '新建角色'), text('New scene', '新建场景'), text('New prop', '新建道具')));
        dialog.setAttribute('aria-label', title.textContent);
        top.append(title);
        const name = el('input', 'fv-cast-name'); name.type = 'text'; name.autofocus = true;
        name.placeholder = word(text('Name', '名字'), text('Name', '名称')); name.setAttribute('aria-label', name.placeholder);
        name.oninput = () => sync();
        name.onkeydown = event => { if (event.key === 'Enter') event.preventDefault(); };
        const tabs = el('div', 'fv-cast-tabs'); tabs.setAttribute('role', 'tablist');
        tabs.setAttribute('aria-label', text('Images', '图片'));
        const uploadTab = button('', text('Upload images', '上传图片'), () => select('upload'));
        const views4 = !scene;
        const aiTab = button('', text('Generate with AI', 'AI 生成'), () => select('ai')); aiTab.hidden = tabs.hidden = true;
        const photoTab = button('', text('From a photo', '从照片生成'), () => select('photo')); photoTab.hidden = true;
        for (const tab of [photoTab, uploadTab, aiTab]) tab.setAttribute('role', 'tab');
        // The three tabs share the width and wrap their words; one under another where a word does not fit its tab.
        // A tab's short words stay with the next word (Russian, Ukrainian); a tab that would take four lines makes the
        // tabs a column, as a word wider than its tab does.
        for (const tab of [photoTab, uploadTab, aiTab]) holdShortWordsIn(tab);
        const tabFit = stackWhenTooWide(tabs, () => [photoTab, uploadTab, aiTab].filter(tab => !tab.hidden), {most: 3});
        // Tab panels are dialog-local, so multiple material panels can coexist.
        const uploadPane = el('div', 'fv-cast-upload'), views = el('div', 'fv-cast-views');
        const aiPane = el('div', 'fv-cast-generate'); aiPane.hidden = true;
        const photoPane = el('div', 'fv-cast-generate fv-cast-photo'); photoPane.hidden = true;
        const imagePane = el('div', 'fv-cast-generate fv-cast-photo'); imagePane.hidden = true;
        if (views4) aiPane.classList.add('fv-cast-photo');
        const status = el('div', 'fv-cast-message'); status.setAttribute('role', 'status'); status.hidden = true;
        const actions = el('div', 'fv-cast-actions');
        const remove = button('fv-cast-delete', word(text('Delete character', '删除角色'), text('Delete scene', '删除场景'), text('Delete prop', '删除道具')), () => deleteCard()); remove.hidden = !id;
        const cancel = button('', text('Cancel', '取消'), () => close());
        const save = button('fv-cast-save', text('Save', '保存'), () => saveCard());
        actions.append(remove, cancel, save);
        // Hover tips (tooltip.js): what each control does; Save's tip names what is still missing (sync).
        const tipOf = (node, name, use) => { node.dataset.fvTipName = name; node.dataset.fvTipUse = use; };
        tipOf(remove, remove.textContent, word(text('Delete this character from the library', '从作品库删除这个角色'), text('Delete this scene from the library', '从作品库删除这个场景'), text('Delete this prop from the library', '从作品库删除这个道具')));
        tipOf(cancel, text('Cancel', '取消'), text('Close without saving', '不保存，关闭'));
        tipOf(save, text('Save', '保存'), text('Keep it in the library to reuse with @', '存进作品库，之后用 @ 引用'));
        tipOf(uploadTab, text('Upload images', '上传图片'), views4 && !id ? text('Add your own views. Empty views are made from one image in its style.', '放入各视角图片，空着的视角按原图风格生成。')
            : text('Use images from this computer', '用电脑上的图片'));
        tipOf(aiTab, text('Generate with AI', 'AI 生成'), views4 ? text('Make the face close-up, front, side and back from a prompt', '按提示词生成脸部特写、正面、侧面和背面')
            : text('Make the images from a prompt', '按提示词生成图片'));
        tipOf(photoTab, text('From a photo', '从照片生成'), text('Make the face close-up, front, side and back from one photo of the person', '用一张人物照片生成脸部特写、正面、侧面和背面'));
        // shown: what the message line says on screen (it may also hold a fuller text for screen readers).
        let shown = '';
        const issue = issueButton(text, () => ({where: CAST_ISSUE, message: shown})); issue.hidden = true;
        // A character's voice, under the pictures: the stretch of an audio file or a video with sound from the start chosen
        // here to the end of the file, at most 15 s; the server keeps that stretch as the card's clip (agent/cast.py).
        const voiceBox = el('section', 'fv-cast-voicefield'); voiceBox.hidden = scene;
        const voiceTitle = el('div', 'fv-cast-vf-title', text('Voice', '声音'));
        voiceBox.setAttribute('aria-label', voiceTitle.textContent);
        const voiceInput = el('input', 'fv-cast-vf-file'); voiceInput.type = 'file'; voiceInput.accept = 'audio/*,video/*'; voiceInput.hidden = true;
        const voiceAdd = button('fv-cast-vf-add', text('Add voice', '添加声音'), () => voiceInput.click());
        tipOf(voiceAdd, voiceAdd.textContent, text('Audio or a video with sound in which only this person speaks. Up to 15 seconds are kept.', '选一段只有这个人说话的音频或视频，最多保留 15 秒。'));
        const voiceMain = el('div', 'fv-cast-vf-main'); voiceMain.hidden = true;
        // The chosen file's name is the person's own: it may be cut short on screen, and its tip says it whole.
        const voiceName = el('div', 'fv-cast-vf-name'); voiceName.tabIndex = 0;
        const voicePlayer = el('div', 'fv-cast-vf-player');
        const voiceRow = el('div', 'fv-cast-vf-row');
        const startLabel = text('Start', '起点');
        const startBox = el('div', 'fv-cast-vf-startbox');
        const startInput = el('input', 'fv-cast-vf-start'); startInput.type = 'number'; startInput.min = '0'; startInput.step = '1'; startInput.inputMode = 'numeric';
        startInput.setAttribute('aria-label', startLabel); tipOf(startInput, startLabel, text('Where the kept part begins', '从哪一秒开始保留'));
        const startLess = button('fv-cast-vf-less', '−', () => nudgeStart(-1)), startMore = button('fv-cast-vf-more', '+', () => nudgeStart(1));
        startLess.setAttribute('aria-label', `${startLabel} −`); startMore.setAttribute('aria-label', `${startLabel} +`);
        const startStep = el('div', 'fv-cast-vf-step'); startStep.append(startLess, startInput, el('span', 'fv-cast-vf-unit', text('s', '秒')), startMore);
        startBox.append(el('span', 'fv-cast-vf-label', startLabel), startStep);
        const voiceKeeps = el('div', 'fv-cast-vf-keeps');
        const voiceReplace = button('fv-cast-vf-replace', text('Replace', '更换'), () => voiceInput.click());
        tipOf(voiceReplace, voiceReplace.textContent, text('Choose another file for the voice', '换一个文件做声音'));
        const voiceRemove = button('fv-cast-vf-remove', text('Remove voice', '移除声音'), () => removeVoice());
        tipOf(voiceRemove, voiceRemove.textContent, text('This character has no voice after you save', '保存后这个角色不再带声音'));
        // Replace and Remove voice are one group at the right: the group moves to the next line first, and only where it
        // does not fit there either does Remove voice take a line of its own, still at the right.
        const voiceKeys = el('div', 'fv-cast-vf-keys'); voiceKeys.append(voiceReplace, voiceRemove);
        voiceRow.append(startBox, voiceKeeps, voiceKeys);
        voiceMain.append(voiceName, voicePlayer, voiceRow);
        const voiceProblem = el('div', 'fv-cast-vf-error'); voiceProblem.setAttribute('role', 'alert'); voiceProblem.hidden = true;
        voiceBox.append(voiceTitle, voiceAdd, voiceMain, voiceProblem, voiceInput);
        dialog.append(top, name, tabs, photoPane, uploadPane, imagePane, aiPane, voiceBox, status, issue, actions); tabs.append(photoTab, uploadTab, aiTab);

        // A refresh notice is plain secondary text; only failures are shown as errors.
        const message = (content, notice = false, spoken = '', fileName = '') => {
            if (closed) return;
            shown = content;
            // A fuller text for screen readers (a refused file's whole name): the line shown is hidden from them instead.
            if (spoken && spoken !== content) {
                const seen = el('span', '', content); seen.setAttribute('aria-hidden', 'true');
                status.replaceChildren(seen, el('span', 'fv-cast-sr', spoken));
            }
            else status.textContent = content;
            // A refused file's name stays on one line with its quotes (media_upload.js holdFileName).
            if (fileName) holdFileName(status.querySelector('[aria-hidden=true]') || status, fileName);
            // A short word (Russian "не") stays on the line of the word it goes with, as in the tabs.
            holdShortWordsIn(status);
            status.hidden = !content; status.classList.toggle('fv-cast-notice', notice);
            issue.hidden = !content || notice;
        };
        const aiBusy = () => aiState.busy || !!generator?.isBusy() || Object.keys(makers).some(key => makerStates[key]?.busy || makers[key]?.isBusy());
        const makerMissing = {photo: text('Generate the views from the photo first', '先用照片生成各视角'),
            image: text('Generate the other views first, or add all four', '先生成其余视角，或放入全部四张图片'), ai: text('Generate the images first', '先生成角色图片')};
        // What is still missing before Save works ('' when nothing is); the button says so on hover and when pressed.
        let missing = '';
        const missingNow = () => picturesMissing() || voiceMissing();
        const picturesMissing = () => !name.value.trim() ? text('Enter a name first', '先填写名字')
            : aiBusy() ? word(text('Wait for the four images to finish', '等待四张图生成完成'), text('Wait for the images to finish', '等待图片生成完成'))
            : keyOf(active) ? makerStates[keyOf(active)]?.done ? '' : makerMissing[keyOf(active)]
            : active === 'upload' || scene ? (frontless ? slots.some(Boolean) : slots[0]) ? '' : frontless ? text('Add an image first', '先添加图片') : text('Add a front image first', '先添加正面图片')
            : aiState.done ? '' : word(text('Generate the images first', '先生成角色图片'), text('Generate the images first', '先生成场景图片'), text('Generate the images first', '先生成道具图片'));
        function sync() {
            const busy = loading || saving;
            name.disabled = busy; remove.disabled = busy;
            uploadTab.disabled = aiTab.disabled = photoTab.disabled = busy;
            const before = missing;
            missing = busy ? '' : missingNow();
            save.disabled = busy;
            // A maker's Generate / Stop / Generate all again stands in the button row; Save shows once its views are done.
            const current = keyOf(active);
            for (const [key, maker] of Object.entries(makers)) if (maker?.action) maker.action.hidden = key !== current;
            save.hidden = !!current && !makerStates[current]?.done;
            if (missing) { save.setAttribute('aria-disabled', 'true'); save.title = missing; save.dataset.fvTipWhy = missing; }
            else { save.removeAttribute('aria-disabled'); save.removeAttribute('title'); delete save.dataset.fvTipWhy; }
            if (before && before !== missing && shown === before) message('');
            for (let index = 0; index < slotUI.length; index++) {
                slotUI[index].choose.disabled = busy; slotUI[index].remove.disabled = busy;
            }
            voiceAdd.disabled = voiceReplace.disabled = voiceRemove.disabled = startInput.disabled = startLess.disabled = startMore.disabled = busy;
        }

        // The voice: null (none), {saved} (the card's own clip), or {file, preview, start, duration, media} for a file chosen
        // here (duration null while unknown or unreadable by the browser: the server then keeps up to 15 s from the start;
        // media once uploaded, so a refused save does not upload it again). Save sends it only when it changed.
        const VOICE_MIN = 2, VOICE_MAX = 15, START_MAX = 86400;
        let voice = null, savedVoice = null, voiceMedia = null, voiceBar = null;
        const seconds = value => String(Math.round(value * 10) / 10);
        const voiceEnd = () => voice?.saved ? voice.saved.end : voice?.duration == null ? null : Math.min(voice.duration, voice.start + VOICE_MAX);
        const voiceStart = () => voice?.saved ? voice.saved.start : voice?.start ?? 0;
        const voiceShort = () => !!voice?.file && voice.duration != null && voice.duration - voice.start < VOICE_MIN;
        const shortWords = () => text('Less than 2 seconds are left from this start. Choose an earlier start or a longer file.', '从这个起点开始不到 2 秒。请把起点提前，或换一个更长的文件。');
        const voiceMissing = () => voiceShort() ? shortWords() : '';
        function voiceFault(content = '') {
            voiceProblem.textContent = content; voiceProblem.hidden = !content;
            // Only a start too late marks the Start box; a file the server cannot read is not about the start.
            voiceBox.classList.toggle('fv-cast-vf-short', !!content && content === shortWords());
        }
        // "Keeps 3–18 s": the numbers and their unit stay on one line, whatever the language puts around them.
        function paintKeeps() {
            const end = voiceEnd();
            voiceKeeps.hidden = end == null;
            if (end == null) return;
            const filled = text('Keeps {start}–{end} s', '保留第 {start}–{end} 秒', {start: '\u0001', end: '\u0002'});
            const fill = part => part.replace('\u0001', seconds(voiceStart())).replace('\u0002', seconds(end));
            const held = /\u0001[^\u0002]*\u0002(?:\s?[^\s.,;:!?。，、]+)?/u.exec(filled);
            voiceKeeps.replaceChildren(...(held ? [el('span', '', fill(filled.slice(0, held.index))), el('span', 'fv-cast-vf-hold', fill(held[0])),
                el('span', '', fill(filled.slice(held.index + held[0].length)))] : [el('span', '', fill(filled))]));
        }
        // The kept stretch only: a play starts at the start and stops at the end (the saved clip is that stretch already).
        const keepToStretch = () => {
            const end = voiceEnd();
            if (!voice?.file || !voiceMedia) return;
            if (voiceMedia.currentTime < voice.start - .05 || (end != null && voiceMedia.currentTime >= end)) voiceMedia.currentTime = voice.start;
        };
        const stopAtEnd = () => {
            const end = voiceEnd();
            if (voice?.file && voiceMedia && end != null && voiceMedia.currentTime >= end) { voiceMedia.pause(); voiceMedia.currentTime = voice.start; }
        };
        function dropPlayer() {
            voiceBar?.detach(); voiceBar = null;
            if (voiceMedia) { voiceMedia.pause?.(); voiceMedia.removeAttribute?.('src'); voiceMedia.remove?.(); }
            voiceMedia = null;
        }
        function paintVoice() {
            dropPlayer();
            voiceAdd.hidden = !!voice; voiceMain.hidden = !voice;
            if (!voice) { voiceFault(''); sync(); return; }
            const fresh = !!voice.file;
            voiceName.hidden = !fresh; startBox.hidden = !fresh;
            if (fresh) { voiceName.textContent = voice.file.name; voiceName.dataset.fvTipName = voice.file.name; startInput.value = String(voice.start); }
            const media = el('audio'); media.preload = 'metadata'; voiceMedia = media;
            if (fresh) {
                const current = voice;
                media.addEventListener('loadedmetadata', () => {
                    if (voice !== current) return;
                    current.duration = Number.isFinite(media.duration) && media.duration > 0 ? media.duration : null;
                    if (current.duration != null) startInput.max = String(Math.max(0, Math.min(START_MAX, Math.floor(current.duration - VOICE_MIN))));
                    voiceChanged();
                });
                media.addEventListener('error', () => { if (voice === current) { current.duration = null; voiceChanged(); } });
                media.addEventListener('play', keepToStretch); media.addEventListener('timeupdate', stopAtEnd);
                startInput.removeAttribute('max');
            }
            media.src = fresh ? voice.preview : voice.saved.clip?.file ? viewURL(voice.saved.clip.file) : api.apiURL?.(voice.saved.clip?.url) || '';
            voicePlayer.replaceChildren(media);
            import('./glass/player_bar.js').then(({attach}) => {
                if (voiceMedia !== media || closed) return;
                try { voiceBar = attach(media, voicePlayer, {t: text, volume: true, speed: true}); } catch { /* a page without media elements */ }
            }).catch(() => {});
            voiceChanged();
        }
        // After the start or the file's length changed: the kept stretch, the short-file line and Save.
        function voiceChanged() {
            paintKeeps();
            voiceFault(voiceShort() ? shortWords() : voiceProblem.textContent === shortWords() ? '' : voiceProblem.textContent);
            sync();
        }
        const SOUND = /\.(wav|mp3|flac|ogg|oga|m4a|aac|opus|wma|aiff?|mp4|m4v|mov|webm|mkv|avi)$/i;
        function chooseVoice(file) {
            if (loading || saving || closed || !file) return;
            if (!/^(audio|video)\//.test(file.type || '') && !SOUND.test(file.name || '')) {
                voiceFault(text('No sound could be read from this file. Choose audio or a video with sound.', '无法从这个文件读出声音。请换一个音频，或换一个有声音的视频。')); return;
            }
            releaseVoice();
            voice = {file, preview: URL.createObjectURL(file), start: 0, duration: null};
            voiceFault(''); paintVoice();
        }
        function removeVoice() {
            if (loading || saving || closed) return;
            releaseVoice(); voice = null; paintVoice(); voiceAdd.focus?.();
        }
        function releaseVoice() { if (voice?.preview) URL.revokeObjectURL(voice.preview); }
        function setStart(value) {
            if (!voice?.file) return;
            voice.start = Math.max(0, Number.isFinite(value) ? value : 0);
            if (voiceMedia && !voiceMedia.paused) voiceMedia.pause?.();
            if (voiceMedia) { try { voiceMedia.currentTime = voice.start; } catch { /* not loaded yet */ } }
            voiceChanged();
        }
        function nudgeStart(direction) {
            if (!voice?.file || startInput.disabled) return;
            const top = startInput.max === '' || startInput.max == null ? START_MAX : Number(startInput.max);
            const next = Math.min(top, Math.max(0, Math.floor(voice.start) + direction));
            startInput.value = String(next); setStart(next);
        }
        startInput.oninput = () => setStart(Number(startInput.value));
        startInput.onchange = () => {
            // Whole seconds, from 0 to the longest start the server takes.
            const value = Math.min(START_MAX, Math.max(0, Math.floor(Number(startInput.value)) || 0));
            startInput.value = String(value); setStart(value);
        };
        voiceInput.onchange = () => { chooseVoice(voiceInput.files?.[0]); voiceInput.value = ''; };
        voiceBox.ondragover = event => { if (scene) return; event.preventDefault(); event.stopPropagation(); };
        voiceBox.ondrop = event => { if (scene) return; event.preventDefault(); event.stopPropagation(); chooseVoice(event.dataTransfer?.files?.[0]); };
        // What Save sends for the voice: a new file's stretch, null once the card's voice was removed, else nothing.
        async function voiceBody() {
            if (scene) return {};
            if (voice?.file) {
                if (!voice.media) voice.media = (await uploadOne(voice.file)).file;
                const end = voiceEnd();
                return {voice: {media: voice.media, start: voice.start, ...(end == null ? {} : {end: Math.floor(end * 1000) / 1000})}};
            }
            return !voice && savedVoice ? {voice: null} : {};
        }
        // A refused picture is named on its own tile; choosing another picture there, or saving again, clears it.
        // A tile too narrow for the words keeps only its red border, and the words go on the line under the pictures.
        let markedBelow = -1;
        function mark(index, content = '') {
            const {slot, problem} = slotUI[index];
            // Clear the line only while it still holds this tile's words, not a later message.
            if (markedBelow === index) { markedBelow = -1; if (shown === problem.dataset.message) message(''); }
            problem.dataset.message = content;
            // One line per clause, so "这张图片" is never split across lines.
            problem.replaceChildren(...content.replace(/([，。]|\. )/g, '$1\n').split('\n').filter(Boolean).map(part => el('span', 'fv-cast-slot-line', part)));
            if (content) problem.append(issueButton(text, () => ({where: CAST_ISSUE, message: content})));
            problem.hidden = !content; slot.classList.toggle('fv-cast-bad', !!content);
            const width = slot.clientWidth;
            if (content && width > 0 && (width < 100 || problem.scrollWidth > problem.clientWidth || problem.offsetHeight > slot.clientHeight / 2)) {
                problem.hidden = true; markedBelow = index; message(content);
            }
        }
        function select(tab) {
            active = tab;
            const picture = keyOf(tab) === 'image';
            uploadPane.hidden = tab !== 'upload' || picture; imagePane.hidden = !picture; aiPane.hidden = tab !== 'ai'; photoPane.hidden = tab !== 'photo';
            for (const [key, node] of [['photo', photoTab], ['upload', uploadTab], ['ai', aiTab]]) {
                node.setAttribute('aria-selected', String(key === tab)); node.tabIndex = key === tab ? 0 : -1;
            }
            sync();
        }
        tabs.onkeydown = event => {
            const order = [[photoTab, 'photo'], [uploadTab, 'upload'], [aiTab, 'ai']].filter(([node]) => !node.hidden);
            if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key) || order.length < 2 || saving || loading) return;
            event.preventDefault();
            const at = order.findIndex(([, key]) => key === active);
            const next = event.key === 'Home' ? 0 : event.key === 'End' ? order.length - 1 : (at + (event.key === 'ArrowRight' ? 1 : order.length - 1)) % order.length;
            select(order[next][1]); order[next][0].focus();
        };
        function release(index) {
            if (slots[index]?.preview) URL.revokeObjectURL(slots[index].preview);
            slots[index] = null;
        }
        function paint(index) {
            const {choose, remove, slot} = slotUI[index], picture = slots[index];
            // The sheet of views is wide: its slot takes a whole row so it shows as what it is.
            slot.dataset.label = picture?.label || '';
            choose.replaceChildren(); let image = null;
            if (picture) {
                image = el('img'); image.alt = '';
                // The remove button waits for the picture, so a slot still loading never looks like a filled one.
                const shown = () => { if (slots[index] === picture) remove.hidden = false; };
                image.onload = image.onerror = shown;
                image.src = picture.preview || viewURL(typeof picture.media === 'string' ? picture.media : picture.media.file);
                choose.append(image);
            } else {
                choose.append(el('span', 'fv-cast-slot-plus', '+'));
                if (!index && !scene) choose.append(el('span', '', text('Front image', '正面图片')));
            }
            remove.hidden = true; if (image?.complete) remove.hidden = false; mark(index); sync();
        }
        // The first picture of a scene card is the one its LoRAs describe: once the person puts their own picture there, or
        // takes it out, the card keeps no LoRAs (only said when there were some to drop).
        const firstChanged = index => { if (scene && index === 0) pickedLoras = pickedLoras || savedLoras.length ? [] : null; };
        function chooseFiles(index, files) {
            if (loading || saving || closed) return;
            if (files.length) firstChanged(index);
            for (const file of Array.from(files).slice(0, SLOTS - index)) {
                release(index);
                slots[index] = {file, label: index || scene ? 'other' : 'front', preview: URL.createObjectURL(file)};
                paint(index++);
            }
            message('');
        }
        for (let index = 0; index < SLOTS; index++) {
            const slot = el('div', 'fv-cast-slot' + (index || scene ? '' : ' fv-cast-front'));
            const input = el('input'); input.type = 'file'; input.accept = 'image/*'; input.hidden = true;
            const label = prop ? text('Image', '图片') : scene ? text('Image {number}', '图片 {number}', { number: index + 1 }) : index ? text('View {number}', '视角 {number}', { number: index }) : text('Front image', '正面图片');
            const choose = button('fv-cast-choose', '', () => input.click()); choose.setAttribute('aria-label', label);
            const remove = button('fv-cast-remove', '×', () => { firstChanged(index); release(index); paint(index); });
            remove.setAttribute('aria-label', text('Remove image', '移除图片'));
            choose.dataset.fvTipName = label; choose.dataset.fvTipUse = text('Choose an image, or drop one here', '选择图片，或把图片拖到这里');
            remove.dataset.fvTipName = text('Remove image', '移除图片'); remove.dataset.fvTipUse = text('Take this image out', '拿掉这张图片');
            input.onchange = () => { chooseFiles(index, input.files); input.value = ''; };
            slot.ondragover = event => { event.preventDefault(); event.stopPropagation(); };
            slot.ondrop = event => { event.preventDefault(); event.stopPropagation(); chooseFiles(index, event.dataTransfer.files); };
            const problem = el('div', 'fv-cast-slot-error'); problem.setAttribute('role', 'alert'); problem.hidden = true;
            // The remove button comes after the text so it stays above it on a narrow tile.
            slot.append(choose, problem, remove, input); slotUI.push({slot, choose, remove, problem});
            (index || scene ? views : uploadPane).append(slot); paint(index);
        }
        uploadPane.append(views);
        function resetDelete() {
            clearTimeout(deleteTimer); deleteTimer = null; confirming = false;
            remove.textContent = word(text('Delete character', '删除角色'), text('Delete scene', '删除场景'), text('Delete prop', '删除道具')); remove.classList.remove('fv-cast-confirm');
        }
        async function load() {
            loading = true; sync();
            try {
                const card = await get(id);
                if (closed) return;
                revision = card.revision; name.value = card.name;
                for (let i = 0; i < SLOTS; i++) release(i);
                // A card may have no front picture (the API does not require one): all its pictures stay, in order, and
                // saving does not ask for a front; the front slot is only reserved while there is a front to keep first.
                frontless = scene || card.images.length > 0 && card.images[0].label !== 'front';
                card.images.slice(0, SLOTS).forEach((picture, index) => { slots[index] = {...picture}; });
                // A card can hold more pictures than the dialog shows (a scene three, a character six): the rest stay as they are.
                beyond = card.images.slice(SLOTS).map(picture => ({media: picture.media, label: picture.label}));
                savedLoras = scene && Array.isArray(card.loras) ? card.loras : []; pickedLoras = null;
                savedVoice = !scene && card.voice ? card.voice : null;
                releaseVoice(); voice = savedVoice ? {saved: savedVoice} : null; voiceFault(''); paintVoice();
                if (savedLoras.length) void generator?.setLoras?.(savedLoras);
                slotUI.forEach((_, index) => paint(index));
                generator?.cancel(); aiState = {busy: false, done: false}; select('upload'); resetDelete();
            } finally {
                loading = false;
                if (!closed) {
                    sync();
                    // The name box was disabled while the card loaded, so focus fell away; return it unless the person already moved on.
                    if (!moved) name.focus();
                }
            }
        }
        async function failure(error) {
            if (closed) return;
            if (error.status === 409 && id) {
                try {
                    await load();
                    message(text('Changed elsewhere. Showing the latest version.', '已在别处修改，已显示最新内容'), true);
                } catch (error) { message(userMessage(error, text, text('Could not show the latest version. Close and open it again.', '未能显示最新内容，请关闭后重新打开。'))); }
            } else {
                const said = userMessage(error, text);
                const own = said === error?.message;
                message(said, false, own && typeof error?.spoken === 'string' ? error.spoken : '', own && typeof error?.fileName === 'string' ? error.fileName : '');
            }
        }
        async function saveCard() {
            if (closed || save.disabled) return;
            if (missing) { message(missing, true); return; }
            // A save tried again clears what the last one said under the voice (a start too late never gets here).
            saving = true; resetDelete(); message(''); voiceFault(''); slotUI.forEach((_, index) => mark(index)); sync();
            let pictures = [];
            try {
                const maker = keyOf(active) ? makers[keyOf(active)] : null;
                pictures = !maker && (active === 'upload' || scene) ? slots.filter(Boolean) : (await (maker || generator).getPictures()).map((picture, index) => ({
                    ...(typeof picture.file === 'string' ? {media: picture.file} : {file: picture.file}),
                    label: picture.label || (index ? 'other' : 'front'),
                }));
                const frontNeeded = !scene && (!!maker || active === 'ai' || !frontless);
                if (!pictures.length || pictures.length > SLOTS || (frontNeeded && !pictures.some(picture => picture.label === 'front'))) {
                    message(word(text('Choose one front image and up to 5 more angles', '选一张正面图片，再加最多 5 张其他角度的图片'),
                        text('Choose up to 3 images', '最多选 3 张图片'), text('Choose one image', '选一张图片')), true); return;
                }
                const images = [];
                for (const picture of pictures) {
                    if (closed) return;
                    // Cache uploads on the slot so retrying a refused save does not upload twice.
                    if (picture.file && !picture.media) picture.media = (await uploadOne(picture.file)).file;
                    images.push({media: picture.media, label: picture.label});
                }
                // A character made anew here is made whole: pictures of the earlier look do not stay behind it.
                if (id && (scene || !maker && active === 'upload')) images.push(...beyond);
                if (closed) return;
                const sound = await voiceBody();
                if (closed) return;
                const body = {name: name.value.trim(), images, ...(scene && pickedLoras ? {loras: pickedLoras} : {}), ...sound};
                await value(await (id ? agentSend(api, 'PATCH', path(id), {revision, ...body})
                    : agentPost(api, '/freevideo/agent/cast', {kind, ...body})), {voice: !!sound.voice});
                maker?.markSaved?.();
                close(); await saved();
            } catch (error) {
                // A voice the server could not read is said under the voice, which keeps the chosen file.
                if (error.field === '/voice' && !closed) { voiceFault(error.message); return; }
                const at = /^\/images\/(\d+)\/media$/.exec(error.field || '');
                const index = at && (active === 'upload' || scene) ? slots.indexOf(pictures[Number(at[1])]) : -1;
                if (index >= 0 && !closed) mark(index, error.message); else await failure(error);
            }
            finally { saving = false; if (!closed) sync(); }
        }
        async function deleteCard() {
            if (loading || saving || closed || revision === undefined) return;
            if (!confirming) {
                confirming = true; remove.textContent = text('Confirm delete', '确认删除'); remove.classList.add('fv-cast-confirm');
                deleteTimer = setTimeout(resetDelete, 3000); return;
            }
            saving = true; resetDelete(); message(''); sync();
            try {
                await value(await agentSend(api, 'DELETE', path(id), {}, {'If-Match': String(revision)}));
                close(); await saved();
            } catch (error) { await failure(error); }
            finally { saving = false; if (!closed) sync(); }
        }
        function close() {
            if (closed) return;
            closed = true; clearTimeout(deleteTimer); tabFit.disconnect();
            generator?.cancel(); generator?.destroy();
            for (const maker of Object.values(makers)) { maker?.cancel(); maker?.destroy(); }
            for (let index = 0; index < SLOTS; index++) release(index);
            dropPlayer(); releaseVoice();
            if (dialog.open) dialog.close(); dialog.remove();
            if (current?.element === dialog) current = null;
            add.focus();
            preset.onClose?.();
        }
        // A click anywhere else in the dialog takes the second step back.
        dialog.addEventListener('keydown', () => { moved = true; }); dialog.addEventListener('pointerdown', () => { moved = true; });
        dialog.onpointerdown = event => { if (confirming && event.target !== remove) resetDelete(); };
        dialog.oncancel = event => { if (event.target !== dialog) return; event.preventDefault(); close(); };
        dialog.onclose = close;
        current = {element: dialog, message, close};
        name.value = ''; select('upload'); document.body.append(dialog); dialog.showModal(); name.focus();
        // The front slot holds it where the picture maker is missing; the maker's own source slot takes it once it loads.
        if (preset.file) chooseFiles(0, [preset.file]);
        if (id) load().catch(error => message(userMessage(error, text, text('Could not open it. Try again.', '未能打开，请重试。'))));
        // A scene has one set of pictures: the chosen option takes the first place, where the Upload tab shows it.
        const pick = file => { if (closed || !scene) return; slots[0] = {media: file, label: 'other'}; pickedLoras = generator?.getLoras?.() ?? null; paint(0); };
        // Scenes and props: the description's candidates. Characters: the four views from each source.
        if (scene) mountGenerator({container: aiPane, api, text, viewURL, kind, onPick: pick, onState: state => {
            if (closed) return;
            aiState = state; sync();
        }}).then(instance => {
            if (closed) { instance?.cancel(); instance?.destroy(); return; }
            generator = instance; aiTab.hidden = !instance; tabs.hidden = !instance; sync();
            if (savedLoras.length) void instance?.setLoras?.(savedLoras);
        });
        else for (const [source, pane] of [['photo', photoPane], ...(id ? [] : [['image', imagePane]]), ['ai', aiPane]]) {
            mountPhoto({container: pane, api, text, viewURL, uploadOne, source, onState: state => {
                if (closed) return;
                makerStates[source] = state; sync();
            }}).then(instance => {
                if (closed) { instance?.cancel(); instance?.destroy(); return; }
                if (!instance) return;
                makers[source] = instance;
                if (source === 'image' && preset.file) instance.preset?.(preset.file);
                if (instance.action) actions.insertBefore(instance.action, save);
                photoTab.hidden = !makers.photo; aiTab.hidden = !makers.ai; tabs.hidden = photoTab.hidden && aiTab.hidden;
                // A new character opens on "From a photo", the quickest way to a card of a real person.
                if (source === 'photo' && !id && !loading && active === 'upload' && !slots.some(Boolean)) select('photo'); else select(active);
            });
        }
        return true;
    }

    // The @ popup reports which characters the prompt currently mentions; they get an accent ring.
    const mentions = event => {
        mentioned = new Set(Array.isArray(event.detail) ? event.detail : []); render();
    };
    window.addEventListener('freevideo-cast-mentioned', mentions);
    window.addEventListener('focus', changed);
    window.addEventListener('freevideo-cast-changed', changed);
    render(); changed();
    // notice: the could-not-read line, which a page showing several libraries may move below all of them.
    return {element, notice: skipped, list: () => rows, get, refresh,
        subscribe(fn) { subscribers.add(fn); return () => subscribers.delete(fn); },
        openNew: (preset = {}) => openDialog(null, preset), openEdit: id => openDialog(id),
        // Whether the library can be used at all (the agent interface is on): false keeps the row hidden.
        ready: probe,
        destroy() {
            if (disposed) return;
            disposed = true; request++; current?.close(); subscribers.clear(); element.remove(); skipped.remove();
            window.removeEventListener('freevideo-cast-mentioned', mentions);
            window.removeEventListener('focus', changed);
            window.removeEventListener('freevideo-cast-changed', changed);
        }};
}

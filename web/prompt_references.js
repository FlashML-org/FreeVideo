// H3 numbers each reference kind separately, in the order of comfy_media.export.
import {caretRect} from './caret_rect.js';
import {listenDialogKey} from './dialog_keys.js';
import {effectiveRows} from './replace_state.js';
import { translatorFor } from './i18n.js';
const titles = {image: 'Picture', video: 'Video', audio: 'Audio'};
const widget = (node, name) => node?.widgets?.find(w => w.name === name);
const linkFor = (node, name) => node?.graph?.links?.[node.inputs?.find(i => i.name === name)?.link];
const sourceFor = (node, name) => node?.graph?.getNodeById(linkFor(node, name)?.origin_id);
// Nodes whose picture or video is a file in ComfyUI input: [kind, the widget that names the file].
const loaders = {LoadImage: ['image', 'image'], LoadVideo: ['video', 'file']};
// The file a connected loader reads, or null when it is not one the prompt model can be given: a node that is muted or
// bypassed, a mask output, a file of another kind, or one that lives in ComfyUI output or temp instead of input.
function loadedFile(owner, name, kind) {
    let link = linkFor(owner, name), source = sourceFor(owner, name);
    for (let hops = 0; source?.type === 'Reroute' && hops < 8; hops++) {
        link = linkFor(source, source.inputs?.[0]?.name); source = sourceFor(source, source.inputs?.[0]?.name);
    }
    const spec = loaders[source?.type];
    if (!spec || spec[0] !== kind || (link?.origin_slot ?? 0) !== 0 || [2, 4].includes(source.mode)) return null;
    const value = widget(source, spec[1])?.value;
    if (typeof value !== 'string') return null;
    const text = value.trim().replace(/\\/g, '/'), note = /^(.+) \[(input|output|temp)\]$/.exec(text), file = note ? note[1] : text;
    return (!note || note[2] === 'input') && file && referenceKind(file) === kind ? file : null;
}

export const referenceInputs = ['reference', ...Array.from({length: 7}, (_, i) => `reference_${i + 2}`)];
export function referenceKind(file) {
    const ext = String(file).split('.').pop().toLowerCase();
    return ['png','jpg','jpeg','webp','bmp','tif','tiff'].includes(ext) ? 'image'
        : ['mp4','mov','webm','mkv','m4v'].includes(ext) ? 'video'
        : ['wav','mp3','flac','ogg','m4a','aac','opus'].includes(ext) ? 'audio' : null;
}

// The raw media list a generate node reads, [] when there is none or it cannot be read.
export const mediaNodeOf = node => sourceFor(node, 'media');
export function mediaRows(node) {
    try { const owner = sourceFor(node, 'media'), rows = effectiveRows(owner, widget(owner, 'assets')); return Array.isArray(rows) ? rows : []; } catch { return []; }
}

export function referenceItems(node) {
    if (linkFor(node, 'conditioning')) return [];
    const refs = [], anchors = {}, seen = new Set();
    const connected = (owner, name, kind) => {
        const link = linkFor(owner, name), source = sourceFor(owner, name);
        const loaded = link ? loadedFile(owner, name, kind) : null;
        return link ? {key: `node:${owner.id}:${name}:${link.origin_id}:${link.origin_slot}`,
            kind, name: source?.title || source?.type || name, ...(loaded ? {loaded} : {})} : null;
    };
    const media = sourceFor(node, 'media');
    if (media) {
        if (['first','last','references'].some(name => linkFor(node, name))) throw new Error('invalid_media');
        const serialized = widget(media, 'assets');
        if (!serialized) throw new Error('unknown_references');
        const rows = effectiveRows(media, serialized), counts = new Map();
        if (!Array.isArray(rows)) throw new Error('invalid_media');
        for (const row of rows) {
            const occurrence = counts.get(row.file) || 0; counts.set(row.file, occurrence + 1);
            if (row.enabled === false) continue;
            const kind = referenceKind(row.file);
            if (!kind) throw new Error('invalid_media');
            const item = {key: row.slot ? `swap:${media.id}:${row.slot}` : `file:${media.id}:${row.file}:${occurrence}`, kind, file: row.file,
                name: row.cast?.name || row.name || row.file.split('/').pop(), assetIndex: rows.indexOf(row),
                ...(row.sound === false && kind === 'video' ? {sound: false} : {})};
            if (row.role === 'reference') refs.push(item);
            else if (kind === 'image' && ['first','last'].includes(row.role) && !anchors[row.role]) anchors[row.role] = item;
            else if (kind === 'image' && row.role === 'middle') continue; // a timed picture: the prompt does not name it
            else throw new Error('invalid_media');
        }
        for (const name of ['first','last']) {
            const item = connected(media, name, 'image');
            if (item && anchors[name]) throw new Error('invalid_media');
            if (item) anchors[name] = item;
        }
        for (const [name, kind] of [...referenceInputs.map(name => [name, 'image']), ['reference_audio','audio']]) {
            const item = connected(media, name, kind); if (item) refs.push(item);
        }
    } else {
        for (const name of ['first','last']) {
            const item = connected(node, name, 'image'); if (item) anchors[name] = item;
        }
        function stack(current) {
            if (!current) return;
            if (seen.has(current.id) || current.type !== 'FreeVideoReference') throw new Error('unknown_references');
            seen.add(current.id); stack(sourceFor(current, 'previous'));
            const items = ['image','video','audio'].map(kind => connected(current, kind, kind)).filter(Boolean);
            if (items.length !== 1) throw new Error('invalid_media');
            refs.push(items[0]);
        }
        stack(sourceFor(node, 'references'));
    }
    // Next to references the keyframes are still guides that the prompt does not name: the pictures it names are the references.
    const ordered = refs.length ? refs : ['first','last'].filter(k => anchors[k]).map(k => ({...anchors[k], role: k}));
    const counters = {image: 0, video: 0, audio: 0};
    return ordered.map(item => ({...item, number: ++counters[item.kind],
        token: `<${titles[item.kind]} ${counters[item.kind]}>`}));
}

// What the prompt model can read: pictures and, as one still frame, videos added in Media or loaded by a connected
// load-image or load-video node (`optional`: the engine leaves such a row out when its file cannot be opened). Audio and
// connected nodes that make their picture only when the graph runs are left out, and keep their labels in the scene;
// only an audio-only scene, or a prompt that is itself encoded elsewhere, is an error.
export function enhancementMedia(items, conditioningLinked = false) {
    const readable = items.filter(row => (row.file || row.loaded) && ['image', 'video'].includes(row.kind));
    // The engine takes up to 8 rows: the ones added in Media come first, connected files fill what is left.
    let room = 8 - readable.filter(row => row.file).length;
    const media = readable.filter(row => row.file || room-- > 0)
        .map(row => ({file: row.file || row.loaded, role: row.role || 'reference', kind: row.kind, number: row.number,
            ...(row.file ? {} : {optional: true})}));
    if (media.length) return media;
    // A prompt encoded elsewhere has nothing here to rewrite; unread connected nodes alone are not an error.
    if (conditioningLinked) throw new Error('connected_media');
    if (items.some(row => !row.file)) return media;
    if (items.length) throw new Error('audio_media');
    return media;
}

export function remapReferences(text, previous, current, removed = '[Removed reference]') {
    const byKey = new Map(current.map(item => [item.key, item.token]));
    const replacement = new Map(previous.map(item => [item.token, byKey.get(item.key) || removed]));
    return text.replace(/<(?:Picture|Video|Audio) \d+>/g, token => replacement.get(token) || token);
}

const bindings = new WeakMap();
export function syncReferencePrompt(node, t = translatorFor(null, false), reset = false) {
    const text = widget(node, 'text');
    if (!text || linkFor(node, 'text') || linkFor(node, 'conditioning')) { bindings.delete(node); return; }
    let items; try { items = referenceItems(node); } catch { return; }
    const previous = reset ? null : bindings.get(node);
    const current = items.map(({key, token}) => ({key, token}));
    if (Array.isArray(previous) && JSON.stringify(previous) !== JSON.stringify(current)) {
        const updated = remapReferences(String(text.value || ''), previous, current, t('[Removed reference]', '[素材已移除]'));
        if (updated !== text.value) { text.value = updated; text.callback?.(updated); node.graph?.change(); }
    }
    bindings.set(node, current);
    window.dispatchEvent(new CustomEvent('freevideo-reference-prompt', {detail: node.id}));
}

// `handles` are the names of characters that can be mentioned: once the caret is past a whole "@name" the mention is
// finished (a character was chosen), so the list does not open again for what is written after it.
// An "@" opens the list after anything: a Chinese character, a letter, a digit, a space, another mention, the start.
// (An address such as name@example.com opens it too; Escape closes it.)
export function mentionAt(text, start, end = start, handles = []) {
    if (start < 1 || start !== end) return null;
    const at = text.lastIndexOf('@', start - 1);
    if (at < 0) return null;
    const query = text.slice(at + 1, start);
    const rest = text.slice(at + 1);
    // A longer name that still begins like what is typed ("苏" and "苏晚") keeps the list open.
    const typing = query.toLowerCase(), longer = handles.some(name => name && name.toLowerCase().startsWith(typing));
    if (!longer && handles.some(name => name && query.length > name.length && rest.startsWith(name)
        && !(/[A-Za-z0-9_]$/.test(name) && /^[A-Za-z0-9_]/.test(rest.slice(name.length))))) return null;
    return /^[\p{L}\p{N}_. \-]{0,64}$/u.test(query) ? {start: at, end: start, query: query.trim().toLowerCase()} : null;
}

export const handleNames = people => people.map(person => person.handle || person.name);

let serial = 0;
// `characters()` lists library characters for the same popup: [{id, name, thumb, blocked}], `blocked` being the reason
// one cannot be used now; `onCharacter(character)` puts its pictures in the media list and may return false to refuse.
export function attachReferencePicker(input, {items, t = translatorFor(null, false), view, host, addMedia, characters = () => [], onCharacter = () => true} = {}) {
    if (!document.querySelector('link[data-freevideo-references]')) {
        const css = document.createElement('link'); css.rel = 'stylesheet';
        css.dataset.freevideoReferences = ''; css.href = new URL('./prompt_references.css', import.meta.url).href;
        document.head.append(css);
    }
    const popup = document.createElement('div'); popup.className = 'fv-reference-picker';
    popup.setAttribute('popover', 'manual'); popup.hidden = true;
    const list = document.createElement('div'); list.className = 'fv-reference-options';
    list.id = `fv-reference-options-${++serial}`; list.setAttribute('role', 'listbox');
    list.setAttribute('aria-label', t('Reference media', '参考素材'));
    popup.append(list); (host || input.closest('dialog') || document.body).append(popup);
    const saved = new Map(['role','aria-autocomplete','aria-controls','aria-expanded','aria-activedescendant']
        .map(name => [name, input.getAttribute(name)]));
    input.setAttribute('role', 'combobox'); input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-controls', list.id); input.setAttribute('aria-expanded', 'false');
    let matches = [], active = 0, range = null, composing = false, disposed = false, dismissed = -1;
    const listeners = [];
    const listen = (target, name, fn, options) => {
        if (name.startsWith('key')) { listeners.push(listenDialogKey(target, name, fn, options)); return; }
        target.addEventListener(name, fn, options); listeners.push(() => target.removeEventListener(name, fn, options));
    };
    function close() {
        if (popup.hidePopover && popup.matches(':popover-open')) popup.hidePopover();
        popup.hidden = true; input.setAttribute('aria-expanded', 'false'); input.removeAttribute('aria-activedescendant');
    }
    function place() {
        if (popup.hidden) return;
        const rect = input.getBoundingClientRect();
        popup.style.width = `${Math.min(Math.max(rect.width, 260), innerWidth - 24)}px`;
        const height = Math.min(popup.scrollHeight, 280);
        popup.style.left = `${Math.max(12, Math.min(rect.left, innerWidth - popup.offsetWidth - 12))}px`;
        const line = caretRect(input);
        popup.style.top = `${Math.max(12, line.bottom + height + 8 < innerHeight ? line.bottom + 4 : line.top - height - 4)}px`;
    }
    const usable = index => Boolean(matches[index]) && !matches[index].character?.blocked;
    // The next row a key can land on, skipping blocked characters; -1 when every row is blocked.
    function step(from, direction) {
        for (let i = 1; i <= matches.length; i++) {
            const index = (from + direction * i + matches.length * 2) % matches.length;
            if (usable(index)) return index;
        }
        return -1;
    }
    function select(index) {
        active = index;
        const options = list.querySelectorAll('[role=option]');
        for (const [i, option] of [...options].entries()) option.setAttribute('aria-selected', String(i === active));
        const selected = options[active];
        if (selected && matches.length && usable(active)) {
            input.setAttribute('aria-activedescendant', selected.id);
            if (selected.offsetTop < list.scrollTop) list.scrollTop = selected.offsetTop;
            else if (selected.offsetTop + selected.offsetHeight > list.scrollTop + list.clientHeight)
                list.scrollTop = selected.offsetTop + selected.offsetHeight - list.clientHeight;
        }
        else input.removeAttribute('aria-activedescendant');
    }
    function insert(value, start, end) {
        input.focus(); input.setSelectionRange(start, end);
        // Preserve the browser's native undo history for prompt edits.
        if (!document.execCommand('insertText', false, value)) {
            input.setRangeText(value, start, end, 'end'); input.dispatchEvent(new Event('input', {bubbles: true}));
        }
    }
    function choose(index) {
        if (!range || !matches[index]) return;
        const item = matches[index], selection = range;
        if (item.character) {
            if (item.character.blocked || onCharacter(item.character) === false) return;
            close(); insert('@' + (item.character.handle || item.character.name) + (/^\s/.test(input.value.slice(selection.end)) ? '' : ' '), selection.start, selection.end); close();
            return;
        }
        close(); insert(item.token + (/^\s/.test(input.value.slice(selection.end)) ? '' : ' '), selection.start, selection.end); close();
    }
    function refresh() {
        if (disposed || composing || input.disabled || input.readOnly || document.activeElement !== input) { close(); return; }
        let everyone = [];
        try { everyone = characters(); } catch {}
        range = mentionAt(input.value, input.selectionStart, input.selectionEnd, handleNames(everyone));
        // Closed with Escape, the list stays closed for that "@" while typing goes on after it.
        if (range?.start !== dismissed) dismissed = -1;
        if (!range || range.start === dismissed) { close(); return; }
        let available = [], invalid = false;
        try { available = items(); } catch { invalid = true; }
        const media = available.filter(item => `${item.name} ${item.token} ${t(item.kind, {image:'图片',video:'视频',audio:'音频'}[item.kind])} ${item.number}`.toLowerCase().includes(range.query));
        const found = everyone.filter(person => person.name.toLowerCase().includes(range.query));
        const people = [...found.filter(person => !person.setting && !person.prop), ...found.filter(person => person.setting), ...found.filter(person => person.prop)];
        const plain = people.filter(person => !person.setting && !person.prop).length, places = plain + people.filter(person => person.setting).length;
        matches = [...people.map(character => ({character})), ...media];
        list.replaceChildren();
        if (!matches.length) {
            const empty = document.createElement('div'); empty.className = 'fv-reference-empty';
            empty.textContent = invalid ? t('Check your media selection.', '请检查素材用途是否冲突。')
                : available.length || everyone.length ? t('No matching characters or media', '没有匹配的角色或素材') : t('Add reference media to use @', '添加参考素材后可使用 @');
            list.append(empty);
            if (!available.length && !everyone.length && !invalid && addMedia) {
                const add = document.createElement('button'); add.type = 'button'; add.textContent = t('Add media', '添加素材');
                add.onpointerdown = e => e.preventDefault();
                add.onclick = () => { close(); addMedia(); }; list.append(add);
            }
        }
        const heading = (en, zh) => { const h = document.createElement('div'); h.className = 'fv-reference-group'; h.setAttribute('role', 'presentation'); h.textContent = t(en, zh); list.append(h); };
        if (plain) heading('Characters', '角色');
        for (const [index, item] of matches.entries()) {
            if (index === plain && index < places) heading('Scenes', '场景');
            if (index === places && index < people.length) heading('Props', '道具');
            if (index === people.length && people.length && media.length) heading('Media', '素材');
            const option = document.createElement('div'); option.id = `${list.id}-${index}`;
            option.className = 'fv-reference-option'; option.setAttribute('role', 'option');
            if (item.character) {
                const person = item.character, face = document.createElement(person.thumb ? 'img' : 'span');
                face.className = 'fv-reference-face';
                if (face.tagName === 'SPAN') { face.textContent = [...String(person.name || '')][0] || ''; face.dataset.initial = ''; }
                else face.alt = ''; if (person.setting) face.dataset.place = ''; else if (person.prop) face.dataset.prop = ''; if (face.tagName === 'IMG') face.src = person.thumb;
                const name = document.createElement('strong'); name.textContent = person.name;
                option.className += ' fv-reference-person'; option.append(face, name);
                if (person.blocked) { option.setAttribute('aria-disabled', 'true'); if (typeof person.blocked === 'string') option.title = person.blocked; }
                option.onpointerdown = e => e.preventDefault(); option.onclick = () => choose(index);
                option.onpointermove = () => { if (usable(index)) select(index); }; list.append(option);
                continue;
            }
            const thumb = document.createElement(item.file && item.kind === 'image' ? 'img' : 'span');
            thumb.className = 'fv-reference-thumb';
            if (thumb.tagName === 'IMG') { thumb.src = view(item.file); thumb.alt = ''; }
            else thumb.textContent = item.kind === 'audio' ? '♫' : item.kind === 'video' ? '▸' : '▧';
            const label = document.createElement('span'), name = document.createElement('strong'), detail = document.createElement('small');
            name.textContent = t({image:'Image',video:'Video',audio:'Audio'}[item.kind], {image:'图片',video:'视频',audio:'音频'}[item.kind]) + ` ${item.number}`;
            detail.textContent = item.name; label.append(name, detail);
            option.append(thumb, label); option.title = item.name;
            option.onpointerdown = e => e.preventDefault(); option.onclick = () => choose(index);
            option.onpointermove = () => select(index); list.append(option);
        }
        const wasHidden = popup.hidden; popup.hidden = false;
        if (wasHidden && popup.showPopover) popup.showPopover();
        input.setAttribute('aria-expanded', 'true'); select(usable(0) ? 0 : step(0, 1)); place();
    }
    listen(input, 'input', refresh); listen(input, 'click', refresh);
    listen(input, 'compositionstart', () => { composing = true; close(); });
    listen(input, 'compositionend', () => { composing = false; refresh(); });
    listen(input, 'keydown', e => {
        if (composing || e.isComposing || e.keyCode === 229 || popup.hidden || e.ctrlKey || e.metaKey || e.altKey) return;
        if (['ArrowDown','ArrowUp'].includes(e.key) && matches.length) {
            e.preventDefault(); e.stopPropagation(); select(step(active < 0 ? 0 : active, e.key === 'ArrowDown' ? 1 : -1));
        } else if ((e.key === 'Enter' || e.key === 'Tab') && !e.shiftKey && matches.length) {
            e.preventDefault(); e.stopPropagation(); if (usable(active)) choose(active);
        } else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); dismissed = range?.start ?? -1; close(); }
    });
    listen(input, 'keyup', e => { if (['ArrowLeft','ArrowRight','Home','End'].includes(e.key)) refresh(); });
    listen(input, 'blur', () => { if (!popup.contains(document.activeElement)) close(); });
    listen(document, 'pointerdown', e => { if (e.target !== input && !popup.contains(e.target)) close(); });
    listen(window, 'resize', place);
    listen(window, 'scroll', e => { if (!popup.contains(e.target)) place(); }, true);
    return {
        refresh,
        // Escape from outside the field (a view that routes keys itself): closes the list as the field's own Escape does.
        dismiss() { if (popup.hidden) return false; dismissed = range?.start ?? -1; close(); return true; },
        open() {
            if (input.disabled || input.readOnly) return;
            let everyone = [];
            try { everyone = characters(); } catch {}
            // The "@" goes in where the caret is, as typed: no space is added before it.
            if (!mentionAt(input.value, input.selectionStart, input.selectionEnd, handleNames(everyone))) insert('@', input.selectionStart, input.selectionEnd);
            dismissed = -1; input.focus(); refresh();
        },
        dispose() { disposed = true; close(); listeners.forEach(stop => stop()); popup.remove(); for (const [name, value] of saved) { if (value === null) input.removeAttribute(name); else input.setAttribute(name, value); } },
    };
}

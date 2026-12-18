// The run device on the Generate key (top-bar-design.md 6.2, 6.6): which machine the next task goes to, on the key's
// second line and in its menu. With no other machine connected none of this shows and the key is as it always was.
// Device names come from other machines: they are only ever written as text.
import { resolveDevice, deviceKeyLine } from './topbar_machines.js';

const KEY = 'freevideo.runDevice';
let machines = {local: {gpu: {name: ''}, enabled: true}, servers: []};
let times = {}, once = '';
const listeners = new Set();
const tell = () => { for (const listener of [...listeners]) listener(); };

function remembered() {
    try {
        const value = JSON.parse(localStorage.getItem(KEY));
        return value && typeof value.id === 'string' ? {id: value.id, name: String(value.name || '')} : null;
    } catch { return null; }
}
function remember(value) {
    try { localStorage.setItem(KEY, JSON.stringify(value)); } catch { /* Chosen for this page only. */ }
}

// The connected devices, for the top bar's list; it repaints when they change.
export const deviceServers = () => machines.servers || [];
export function onDeviceChange(listener) { listeners.add(listener); return () => listeners.delete(listener); }
// What the device list says: {local, servers} as topbar_machines.js reads them.
export function setMachines(input) { machines = input; tell(); }
// Each device's own estimate for this request, by id. A device without one shows no time: never another device's.
export function setDeviceTimes(value) { times = value || {}; tell(); }
export function chooseDevice({id, name}) { once = ''; remember({id, name: id === 'local' ? '' : name}); tell(); }
// A task was sent: the one-time "now using this computer" sentence has been seen.
export function deviceTaskSent() { if (once) { once = ''; tell(); } }

export function deviceNow(t, fits) {
    const state = resolveDevice(machines, fits, remembered(), t);
    if (state.moved) { remember({id: 'local', name: ''}); once = state.notice; }
    return {...state, notice: state.blocked ? state.notice : once};
}

const make = (tag, cls, text) => { const node = document.createElement(tag); if (cls) node.className = cls; if (text != null) node.textContent = text; return node; };

// Whether name and time fit side by side in the key's own content width.
function together(key, line, name, time) {
    const room = key.clientWidth;
    if (!room) return true;
    const box = getComputedStyle(key), style = getComputedStyle(line), pen = document.createElement('canvas').getContext('2d');
    // Measured in the line's own font for layout, not drawn into a picture (those take web/fonts.js).
    pen.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`; const width = pen.measureText(`${name} · ${time}`).width;
    return width <= room - parseFloat(box.paddingLeft) - parseFloat(box.paddingRight);
}

// key, line: the Generate key and its second line; more, menu: its ▾ and that menu; refresh: repaint the key.
export function attachRunDevice({t, key, line, more, menu, row, refresh, nameOnly = () => false}) {
    const group = make('div', 'fv-run-device'); group.setAttribute('role', 'group'); group.setAttribute('aria-label', t('Run on', '运行设备'));
    const note = make('p', 'fv-run-device-note'); note.setAttribute('role', 'status');
    let state = null, shown = null, drawn = '';
    // A name uses what the menu has left (at most 380 wide); cut, its row's hover card says it in full. Measured once the
    // menu is open (a closed one has no size).
    const markCut = () => requestAnimationFrame(() => {
        for (const item of group.querySelectorAll('.fv-run-device-row')) {
            const name = item.querySelector('.fv-run-device-name');
            if (name && name.scrollWidth > name.clientWidth) item.dataset.fvTipName = item.dataset.fvName; else delete item.dataset.fvTipName;
        }
    });
    more.addEventListener('toggle', () => { if (more.open) markCut(); });
    const drawMenu = () => {
        const signature = JSON.stringify([state.id, state.choices]);
        if (signature === drawn) return;
        drawn = signature;
        group.replaceChildren(make('div', 'fv-run-device-title', t('Run on', '运行设备')));
        for (const choice of state.choices || []) {
            const item = make('button', 'fv-run-device-row'); item.type = 'button'; item.setAttribute('role', 'menuitemradio');
            item.setAttribute('aria-checked', String(choice.id === state.id));
            const name = make('span', 'fv-run-device-name', choice.name);
            item.append(make('span', 'fv-run-device-check', choice.id === state.id ? '✓' : ''), name, make('span', 'fv-run-device-busy', choice.busy || ''));
            item.dataset.fvName = choice.name;
            item.onclick = () => { more.open = false; chooseDevice(choice); };
            group.append(item);
        }
        // Rows drawn again while the menu is open are measured again (a closed menu has no size: nothing is marked).
        markCut();
    };
    function paint(estimate) {
        state = deviceNow(t);
        const on = Boolean(state.choices) || state.blocked;
        // The attribute's value is the language: the narrow key is sized for its words.
        if (on) row.dataset.device = t('en', 'zh'); else delete row.dataset.device;
        // The console that holds the key is told too (no :has() in the stylesheets: web/has_mirror.js says why).
        const box = key.closest('.fvs-console');
        if (box) { if (on) box.dataset.runDevice = row.dataset.device; else delete box.dataset.runDevice; }
        if (note.textContent !== state.notice) note.textContent = state.notice;
        note.hidden = !state.notice;
        if (state.notice && !note.isConnected) key.closest('.fv-sc-foot, .fvs-console')?.append(note);
        if (!on) {
            group.remove(); delete menu.dataset.runDevice; drawn = ''; shown = null;
            if (line.dataset.device) { delete line.dataset.device; line.replaceChildren(); }
            return false;
        }
        drawMenu();
        if (state.choices && group.parentNode !== menu) menu.append(group);
        if (group.parentNode === menu) menu.dataset.runDevice = ''; else delete menu.dataset.runDevice;
        const choice = state.choices?.find(item => item.id === state.id);
        const time = !choice || nameOnly() ? '' : choice.id === 'local' ? estimate : times[choice.id] || '';
        shown = choice ? {...deviceKeyLine({id: choice.id, name: choice.name, time}, !time || together(key, line, choice.name, time)), id: choice.id, full: choice.name} : null;
        line.dataset.device = 'true'; line.dataset.empty = String(!shown);
        const parts = !shown ? [] : [...(shown.name ? [make('span', 'fv-key-device', shown.name)] : []),
            ...(shown.time ? [make('span', 'fv-key-time', (shown.name ? ' · ' : '') + shown.time)] : [])];
        if (line.textContent !== parts.map(part => part.textContent).join('')) line.replaceChildren(...parts);
        return true;
    }
    // Another device's key says in its hover card where the work goes, whole, and the time the line had no room for.
    function tip() {
        if (!shown || shown.id === 'local') { delete key.dataset.fvTipWide; return; }
        key.dataset.fvTipWide = '';
        key.dataset.fvTipName = shown.full;
        if (shown.hover) key.dataset.fvTipUse = shown.hover;
    }
    listeners.add(refresh);
    const watch = typeof ResizeObserver === 'function' ? new ResizeObserver(() => { if (row.hasAttribute('data-device')) refresh(); }) : null;
    watch?.observe(key);
    return {paint, tip, active: () => row.hasAttribute('data-device'), blocked: () => Boolean(state?.blocked), notice: () => state?.notice || '',
        dispose() { listeners.delete(refresh); watch?.disconnect(); group.remove(); note.remove(); }};
}

// The creation panel's settings column (three-column layout): the controls the bottom console kept behind chips and trays
// stand here as sections, top to bottom, in the order of the picture view's left column. Nothing is rebuilt: the same
// elements move, so every handler and the saved values stay where they were.
import { button as railButton, section as ivSection } from './image_view_ui.js';
const el = (cls, tag = 'div') => { const e = document.createElement(tag); e.className = cls; return e; };

export function layoutColumns({t, controls, consoleUI, parts, fold, rail}) {
    // Everything the column moves is remembered by its old parents' child lists, so restore() puts the console back as it was
    // (the editor borrows the console bar as it is) and apply() lays the column out again.
    const promptTools = consoleUI.element.querySelector('.fv-prompt-tools');
    const expand = promptTools?.querySelector('.fv-ed-expand'); // the prompt history key is added to promptTools after this runs, so the whole holder moves
    const movers = [promptTools, expand, parts.media, parts.mention, parts.enhance, parts.size, parts.duration, parts.quality, ...(parts.qualityMore || []), parts.pass, parts.runbar, consoleUI.slot, consoleUI.element.querySelector('.fvs-console-prompt'),
        ...consoleUI.trays.querySelectorAll('[data-tray]')].filter(Boolean);
    const parents = [...new Set([controls, ...movers.map(node => node.parentNode).filter(Boolean)])];
    const before = parents.map(parent => [parent, [...parent.childNodes]]);
    let built = null, dragged = 0; // the least height of the prompt box, once pulled by hand
    const apply = () => { rail.querySelectorAll('.fv-sc-rail-icon').forEach(node => node.remove()); built = build(); };
    // The Enhance chip's own bar (switch, versions) follows the chip wherever it stands; studio.js sets it next to the chip.
    const barOf = () => { const next = parts.enhance?.nextElementSibling; return next?.classList.contains('fv-enhance-bar') ? next : null; };
    const dressed = [];
    const dress = (node, ...names) => { if (!node) return; node.classList.add(...names); dressed.push([node, names]); };
    const restore = () => {
        const bar = barOf();
        built?.stopFit?.();
        for (const [node, names] of dressed.splice(0)) node.classList.remove(...names);
        controls.querySelector('.fv-sc-tools')?.watch?.disconnect();
        for (const tray of controls.querySelectorAll('[data-pinned]')) { delete tray.dataset.pinned; tray.open = false; } /* the console starts with its trays put away */
        // Nodes that joined a parent after the snapshot was taken (the prompt history key, the reverse-prompt key) are no part of
        // what the column built, so they stay where they stand: put back after their old neighbour, or first when they led.
        const remembered = new Set(before.flatMap(([, nodes]) => nodes)), mine = new Set([built?.head, built?.scroll, built?.foot, fold, rail]);
        const late = before.map(([parent]) => [parent, [...parent.childNodes].filter(node => !remembered.has(node) && !mine.has(node) && node !== consoleUI.slot)]);
        const neighbours = new Map(late.flatMap(([parent, nodes]) => nodes.map(node => [node, node.previousSibling])));
        for (const [parent, nodes] of before) parent.replaceChildren(...nodes);
        for (const [parent, nodes] of late) for (const node of nodes) {
            const after = neighbours.get(node);
            if (after && after.parentNode === parent) after.after(node); else parent.prepend(node);
        }
        // The status line stands first in the dock, as it does before the column is built (studio.js).
        controls.prepend(consoleUI.slot);
        fold.remove(); rail.remove(); delete controls.dataset.columns; controls.classList.remove('fv-sc-col');
        parts.mention?.querySelector('.fv-sc-mention-name')?.remove(); parts.mention?.classList.remove('fv-sc-mention');
        if (bar) parts.enhance.after(bar);
        if (parts.enhanceStatus) consoleUI.slot.append(parts.enhanceStatus);
    };
    compactHook(controls);
    apply();
    return {apply, restore, get parts() { return built; }};
    function build() {
    const box = consoleUI.element, scroll = el('div fv-sc-scroll fv-sc-col'), foot = el('div fv-sc-foot');
    // The sections are the picture view's own (image_view_ui.js section): an icon and a small grey title, a rule between them;
    // the advanced one folds, closed until opened, and the choice is kept under the studio's own key.
    const section = (name, label, iconName, content, options = {}) => {
        const made = ivSection(name, {title: label, iconName, store: 'freevideo.studio.sections', ...options});
        made.element.classList.add('fv-sc-section'); made.body.append(...content.filter(Boolean)); return made;
    };
    const head = el('div fv-sc-head'), headTitle = el('strong fv-sc-head-title', 'strong'); headTitle.textContent = t('Create', '创作面板');
    head.append(headTitle, fold);
    const prompt = box.querySelector('.fvs-console-prompt');
    const tools = el('div fv-sc-tools fv-iv-prompt-bar');
    if (parts.mention && !parts.mention.querySelector('.fv-sc-mention-name')) { // the @ stands with its name, so it reads as the character picker
        const name = el('span fv-sc-mention-name', 'span'); name.textContent = t('Character', '角色');
        name.classList.add('fv-iv-btn-label'); parts.mention.append(name); parts.mention.classList.add('fv-sc-mention');
    }
    // The keys of the row wear the picture view's text-key class, so one rule set draws both rows.
    for (const key of [parts.media, parts.mention, parts.enhance]) dress(key, 'fv-iv-text-btn');
    dress(parts.media?.querySelector('.fvs-chip-label'), 'fv-iv-btn-label'); dress(parts.enhance?.querySelector(':scope>span'), 'fv-iv-btn-label');
    const bar = barOf();
    tools.append(...[parts.media, parts.mention, parts.enhance].filter(Boolean), el('fv-iv-grow', 'span'));
    // Prompt history, the writing guide and the draft note stand at the head of the section, as the picture view puts its add key; Expand ends the row.
    if (expand) tools.append(expand);
    // The row stays on one line: when its words do not fit, its keys keep their icons only (their hover cards still name them).
    // The enhance bar's keys (cancel, rewrite again, the two versions) stand in the row too, so they are measured with the keys
    // and Expand. When even the icons do not fit, the row wraps as a whole: the keys and Expand keep the first line and the
    // bar takes the line under them, so no key stands alone on a line.
    const fitTools = () => {
        if (!tools.isConnected) return; delete tools.dataset.compact; delete tools.dataset.wrap;
        const over = () => {
            const keys = [...tools.children].filter(node => !node.classList.contains('fv-iv-grow') && node.getClientRects().length);
            return keys.reduce((sum, node) => sum + node.getBoundingClientRect().width, 0) + (parseFloat(getComputedStyle(tools).columnGap) || 0) * (keys.length - 1) > tools.clientWidth + 1;
        };
        if (!over()) return;
        tools.dataset.compact = 'true';
        if (over()) tools.dataset.wrap = 'true';
    };
    tools.watch = typeof ResizeObserver === 'function' ? new ResizeObserver(fitTools) : null; tools.watch?.observe(tools); document.fonts?.ready?.then(fitTools).catch?.(() => {});
    if (bar) tools.watch?.observe(bar);  // its keys come and go as a rewrite starts and ends
    const mediaTray = consoleUI.trays.querySelector('[data-tray=media]');
    const trays = ['lora', 'advanced'].map(id => consoleUI.trays.querySelector(`[data-tray=${id}]`));
    trays.forEach(tray => { // these two stay open in the column; the console's click-away closing leaves them be
        if (!tray) return;
        tray.open = true; tray.dataset.pinned = 'true';
    });
    const advanced = section('advanced', t('Advanced options', '高级选项'), 'sliders', trays, {fixed: false, open: false});
    // Opened at the foot of the column, the new rows would stand below the fold: bring the section's head to the top once it
    // has grown (before that there is nothing to scroll to). Opened by Generate for a field left empty in it, which has the
    // focus: that field, with its sentence, in place of the head.
    advanced.element.addEventListener('fv-iv-section', async () => {
        if (!advanced.isOpen()) return;
        await Promise.allSettled(advanced.body.parentElement.getAnimations?.().map(growing => growing.finished) ?? []);
        if (!advanced.isOpen()) return;
        const field = document.activeElement;
        if (field?.matches('input') && advanced.body.contains(field)) field.scrollIntoView?.({block: 'center'});
        else advanced.element.scrollIntoView?.({block: 'start', behavior: 'smooth'});
    });
    scroll.append(
        // The rewrite's line stands right under the key row, by the rewrite key it is about.
        section('prompt', t('Prompt', '提示词'), 'prompt', [prompt, tools, parts.enhanceStatus, bar, mediaTray].filter(Boolean), {fixed: true, actions: [promptTools].filter(Boolean)}).element,
        section('size', t('Frame & size', '画幅与尺寸'), 'size', [parts.size], {fixed: true}).element,
        section('duration', t('Duration', '时长'), 'clock', [parts.duration], {fixed: true}).element,
        section('quality', t('Quality', '质量'), 'gen', [parts.quality, ...(parts.qualityMore || [])], {fixed: true}).element,
        section('pass', t('Second pass', '二采'), 'split', [parts.pass], {fixed: true}).element,
        advanced.element);
    // On the narrow rail every section has its own icon, in the column's order; it opens the drawer at that section.
    const railIcons = [['prompt', 'prompt', t('Prompt', '提示词')], ['size', 'size', t('Frame & size', '画幅与尺寸')], ['duration', 'clock', t('Duration', '时长')],
        ['quality', 'gen', t('Quality', '质量')], ['pass', 'split', t('Second pass', '二采')], ['advanced', 'sliders', t('Advanced options', '高级选项')]];
    for (const [name, iconName, label] of railIcons) {
        rail.append(railButton('fv-iv-icon-btn fv-sc-rail-icon', {iconName, name: label, onClick: () => {
            const body = controls.closest('.fv-body'); body?.studioPanels?.setPanel('left', true);
            const target = scroll.querySelector(`[data-section=${name}]`);
            if (name === 'advanced') advanced.open(true);
            requestAnimationFrame(() => target.scrollIntoView({block: 'start'}));
        }}));
    }
    foot.append(consoleUI.slot, parts.runbar); // the status line (notes, what will download first) stands above Generate
    controls.replaceChildren(head, scroll, foot, rail);
    controls.dataset.columns = 'true';
    controls.classList.add('fv-sc-col'); // the narrow rail's keys are the picture view's icon keys: its rules reach the whole column, rail included
    return {scroll, foot, head, stopFit: fitPrompt(controls, scroll, foot)};
    }

    // The prompt box follows its text (panel_shell.css). Here is only what CSS cannot say: how tall it may be before Quality
    // (in one column: the main button) would leave the screen, and the least height after it was pulled by hand.
    function fitPrompt(controls, scroll, foot) {
        const section = scroll.querySelector('[data-section=prompt]'), quality = scroll.querySelector('[data-section=quality]');
        const area = section.querySelector('.fv-prompt-editor textarea'), editor = area?.closest('.fv-prompt-editor');
        if (!area || typeof ResizeObserver !== 'function') return null;
        const own = typeof CSS !== 'undefined' && CSS.supports?.('field-sizing', 'content');
        let around = 0, watched = null; // around: what the editor holds beside the text box
        // Without field-sizing the height is set from the text.
        const follow = () => {
            if (own || !area.getClientRects().length) return;
            const top = area.scrollTop, column = scroll.scrollTop, body = watched?.scrollTop;
            area.style.height = '0px';
            area.style.height = `${area.scrollHeight + area.offsetHeight - area.clientHeight}px`;
            area.scrollTop = top; scroll.scrollTop = column; if (watched) watched.scrollTop = body;
        };
        const fit = () => {
            const body = controls.closest('.fv-body');
            if (!body || !section.isConnected || !area.getClientRects().length) return;
            if (watched !== body) { watched = body; sizes.observe(body); }
            const scale = section.getBoundingClientRect().height / section.offsetHeight || 1;
            const tall = area.offsetHeight, rect = node => node.getBoundingClientRect();
            const room = getComputedStyle(scroll).overflowY === 'visible' // one column: the whole page scrolls
                ? body.clientHeight - (rect(foot).bottom - rect(section).top) / scale + tall
                : scroll.clientHeight - ((rect(quality.getClientRects().length ? quality : section).bottom - rect(scroll).top) / scale + scroll.scrollTop) + tall;
            const most = Math.max(170, Math.floor(room));
            section.style.setProperty('--fv-prompt-max', `${most}px`);
            // A tall window starts the box taller, as it always has (prompt_references.css).
            const least = window.matchMedia('(min-height:960px) and (min-width:681px)').matches ? Math.min(340, Math.round(Math.max(170, window.innerHeight * .24))) : 170;
            section.style.setProperty('--fv-prompt-min', `${Math.min(Math.max(least, dragged), most)}px`);
            around = editor.offsetHeight - area.offsetHeight;
            follow();
        };
        // None of these changes size with the text box, so measuring never feeds itself.
        const sizes = new ResizeObserver(fit);
        for (const node of [foot, ...[...scroll.children].filter(node => node !== section && node.dataset.section !== 'advanced'),
            ...[...section.querySelector('.fvs-console-prompt').parentNode.children].filter(node => !node.contains(area))]) sizes.observe(node);
        // The resize corner writes a height on the editor: that is the new least height of the box.
        const pulled = new MutationObserver(() => {
            const height = parseFloat(editor.style.height);
            if (!height) return;
            dragged = Math.max(170, Math.round(height - around));
            editor.style.height = ''; fit();
        });
        pulled.observe(editor, {attributes: true, attributeFilter: ['style']});
        const value = Object.getOwnPropertyDescriptor(area, 'value');
        if (!own) {
            const base = value || Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value');
            // Reusing a work or taking a saved prompt writes the box without an input event.
            Object.defineProperty(area, 'value', {configurable: true, enumerable: true, get() { return base.get.call(this); }, set(next) { base.set.call(this, next); follow(); }});
            area.addEventListener('input', follow);
        }
        return () => {
            sizes.disconnect(); pulled.disconnect();
            if (own) return;
            area.removeEventListener('input', follow); area.style.height = '';
            if (value) Object.defineProperty(area, 'value', value); else delete area.value;
        };
    }
}

// Compact layout (Settings > Appearance): the column keeps the prompt and Create; the rest stays built, only not shown.
function compactHook(controls) {
    const paint = on => { controls.dataset.compact = String(!!on); };
    try { paint(localStorage.getItem('freevideo.studio.compact') === '1'); } catch { paint(false); }
    const onCompact = event => { if (controls.isConnected) paint(event.detail); else window.removeEventListener('fv-studio-compact', onCompact); };
    window.addEventListener('fv-studio-compact', onCompact);
}

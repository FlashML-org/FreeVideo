// One editor control. The queued request remains an immutable graph snapshot.
// Each level is a complete plan (freevideo_engine/tiers.py): Light and Medium are two-pass 8 + 3,
// told apart by the learned upscale factor (Medium starts from a larger first pass); High and Max
// sample 16 and 20 steps once, both with the guarded step cache. `upscale` is 2 for every single-pass level.
const frozen = rows => Object.freeze(rows.map(row => Object.freeze({...row})));
// Steps as words: "8 steps", "1 step", "8 + 3 steps" (the second pass's steps after the plus). One sentence each, so a
// language whose nouns change with the number writes plural forms for them.
export const stepsWords = (t, steps, twoPass = false, refine = 3) => twoPass
    ? t('{steps} + {refine} steps', '{steps} + {refine} 步', {steps, refine})
    : steps === 1 ? t('1 step', '1 步') : t('{steps} steps', '{steps} 步', {steps});
export const SAMPLING_EFFORTS = frozen([
    {name: 'Light', zh: '轻量', steps: 8, twoPass: true, stepCache: null, upscale: 2, color: '#3dd6b5'},
    {name: 'Medium', zh: '标准', steps: 8, twoPass: true, stepCache: null, upscale: 1.5, color: '#4ea8ff'},
    {name: 'High', zh: '精细', steps: 16, twoPass: false, stepCache: 'easycache-av', upscale: 2, color: '#9d7bff'},
    {name: 'Max', zh: '极致', steps: 20, twoPass: false, stepCache: 'easycache-av', upscale: 2, color: '#ffa94d'},
]);
// The Fast level, listed before Light where the planner admits it (grid.fast_mode). The engine takes its steps from the
// `fast_mode` input, so it is never matched from step counts. Its one line of description is here.
export const FAST_EFFORT = Object.freeze({name: 'Fast', zh: '极速', fast: true, steps: 2, twoPass: false, stepCache: null, upscale: 2, color: '#35d0e6'});
// Its name again as an [English, Chinese] pair, like the line below, so that the language files carry it (i18n_extract
// collects pairs, not this object); scripts/test_effort_names_catalog.mjs holds the two the same.
export const FAST_NAME = Object.freeze(['Fast', '极速']);
export const FAST_OPTION_TEXT = Object.freeze(['Faster; no second pass; fine detail may flicker', '更快，不做二采，画面细节可能闪烁']);
// What a capability grid offers of it (capabilities.fast_mode, listed by the planner, a Mac included).
export const fastOfferOf = grid => grid?.fast_mode?.listed === true ? grid.fast_mode : null;
// The reason the Fast level is not offered here, in the page's words, or '' (it is simply not listed): an installation whose
// model does not run it is told which model it needs and where to get it.
// A level's name and the 档 after it never break across lines. The catalog keeps plain words; when the sentence is shown, the
// level's own name in this language (and a 档 / 檔 right after it) is joined with word joiners, as i18n.js holdNames does for the
// page's other text; a sentence that came through t() is already held, and is left as it is.
export function keepLevelName(text, name) {
    if (!text || !name || !/[\u3400-\u9fff]/.test(name)) return text;
    const pattern = new RegExp(name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '[档檔]?', 'g');
    return text.replace(pattern, found => [...found].join('\u2060'));
}
export function fastUnavailableText(t, grid) {
    return keepLevelName(fastUnavailableWords(t, grid), effortName(t, FAST_EFFORT));
}
function fastUnavailableWords(t, grid) {
    const fast = grid?.fast_mode;  // a Mac is never told to switch models: its listing carries no `needs`
    if (!fast || fast.listed || fast.needs !== 'int8_model') return '';
    // The launcher's own count and rounding (Main.qml bytes()), so the page and the launcher show the same number.
    const size = Number.isFinite(fast.download_bytes) && fast.download_bytes > 0 ? `${(fast.download_bytes / 1e9).toFixed(1)}\u00a0GB` : '';
    const extra = Number.isFinite(fast.fast_bytes) && fast.fast_bytes > 0 ? `${(fast.fast_bytes / 1e9).toFixed(1)}\u00a0GB` : '';
    if (size && extra) return t('Fast needs the model that supports it (about {size} to download, plus about {fast} the first time you use Fast). Choose \u201cSwitch model\u201d on the launcher\u2019s launch page; right after a fresh install, it appears the next time you open the launcher.',
        '极速档需要换用支持极速档的模型（下载约 {size}，首次使用极速档另需约 {fast}）。请在启动器的启动页选择\u201c更换模型\u201d；刚装好时，这个选项要到下次打开启动器才出现。', { size, fast: extra });
    if (size) return t('Fast needs the model that supports it (about {size} to download). Choose \u201cSwitch model\u201d on the launcher\u2019s launch page; right after a fresh install, it appears the next time you open the launcher.',
        '极速档需要换用支持极速档的模型（下载约 {size}）。请在启动器的启动页选择\u201c更换模型\u201d；刚装好时，这个选项要到下次打开启动器才出现。', { size });
    return t('Fast needs the model that supports it. Choose \u201cSwitch model\u201d on the launcher\u2019s launch page; right after a fresh install, it appears the next time you open the launcher.',
        '极速档需要换用支持极速档的模型。请在启动器的启动页选择\u201c更换模型\u201d；刚装好时，这个选项要到下次打开启动器才出现。');
}
// Whether a capabilities answer says anything about the Fast level: a ready grid, or a Mac's fast_only answer (no grid,
// only the listing; its status stays unavailable for every other reader).
export const fastAnswered = grid => grid?.version === 1 && (grid.status === 'ready' || grid.fast_only === true);
// Mac runs the same plans; retain platform identity for its legacy High alias.
const macLevels = new WeakSet();
// A Mac's levels with Fast in front keep that identity. unavailable: why the Fast level cannot be chosen on this
// installation (capabilities.fast_mode.needs, for example its model is not installed); it is then shown greyed, its
// tooltip says why, and choosing it shows the reason instead.
export const withFastLevel = (levels, offer, unavailable = '') => {
    if (!offer && !unavailable) return levels;
    const listed = frozen([offer ? FAST_EFFORT : Object.freeze({...FAST_EFFORT, unavailable}), ...levels]);
    if (macLevels.has(levels)) macLevels.add(listed);
    return listed;
};
// The set in use on the launcher's acceleration page (a grid's `acceleration`: {at, name, original, request}). One whose steps
// are a level's is that level; any other is one more level at the end, named by the person.
export const setLevelOf = (levels, chosen) => {
    const r = chosen?.request;
    if (!r || !Number.isInteger(r.base_steps)) return null;
    if (r.fast_mode && r.fast_mode !== 'none') return levels.find(tier => tier.fast) ?? null;
    const row = {steps: r.base_steps, twoPass: r.two_pass === true, refine: r.refine_steps, stepCache: stepCacheOf(r.step_cache),
        upscale: r.two_pass === true ? upscaleOf(r.upscale_factor) : 2};
    return levels.find(tier => !tier.fast && tier.steps === row.steps && tier.twoPass === row.twoPass && tier.stepCache === row.stepCache
        && tier.upscale === row.upscale && (!row.twoPass || row.refine === (tier.refine ?? 3)))
        ?? Object.freeze({name: 'Set', zh: '', chosen: true, at: chosen.at, label: chosen.name || '', original: chosen.original === true,
            keeps: Boolean(r.model_lora) && r.two_pass === true, ...row});
};
export const withSetLevel = (levels, chosen) => {
    const tier = setLevelOf(levels, chosen);
    if (!tier?.chosen || levels.includes(tier)) return levels;
    const listed = frozen([...levels, tier]);
    if (macLevels.has(levels)) macLevels.add(listed);
    return listed;
};
// The quality levels as the person has them (GET /freevideo/levels, freevideo_engine/levels.py): each of the five with the numbers
// they gave it (`changed`), then those they saved, by id. `maker`: made with another acceleration, whose counts are its own;
// `quick`: that acceleration makes a whole video in one run (`fast_mode`), as Fast does, and no other;
// `keeps`: two passes with an acceleration LoRA of its own (`model_lora`), so the parts of a video made in parts keep the level's own steps;
// `asked`: a video names the level (`at`), as more than its numbers goes with it, or as its two passes are made only for a level. One that cannot be had here is told so and
// is made as ours, or cannot be chosen when it is the person's own (`lost`).
// `whyNot(row)`: what is said of a level of their own that cannot be used now (this computer has not what it needs, or it was turned off).
export const withOwnLevels = (levels, rows, whyNot = () => '') => {
    if (!Array.isArray(rows) || !rows.some(row => row?.own || row?.changed?.length)) return levels;
    const quick = request => Boolean(request.fast_mode) && request.fast_mode !== 'none';
    const numbers = request => ({steps: request.base_steps, twoPass: request.two_pass === true, refine: request.two_pass === true ? request.refine_steps : undefined,
        stepCache: stepCacheOf(request.step_cache), upscale: request.two_pass === true ? upscaleOf(request.upscale_factor) : 2,
        maker: Boolean(request.model), keeps: Boolean(request.model_lora) && request.two_pass === true, quick: quick(request), asked: Boolean(quick(request) || request.model || request.attention || request.two_pass === true && request.base_steps !== 8)});
    const said = row => ({at: row.at, lost: row.usable === false, stopped: row.stopped === true});
    const five = levels.map(tier => {
        const row = tier.chosen ? null : rows.find(one => !one.own && one.id === tier.name.toLowerCase());
        if (!row?.changed?.length) return tier;
        // Fast with other steps is no Fast mode any more: it is made like any other level.
        return {...tier, changed: true, ...said(row), ...(row.usable && Number.isInteger(row.request?.base_steps) ? {...numbers(row.request),
            fast: quick(row.request) ? tier.fast : undefined} : {})};
    });
    const own = rows.filter(row => row.own && typeof row.id === 'string').map(row => ({name: row.id, zh: '', chosen: true, own: true, label: row.name || '', original: false,
        ...said(row), ...(row.usable === false || row.stopped === true ? {unavailable: whyNot(row) || undefined} : {}), ...(Number.isInteger(row.request?.base_steps) ? numbers(row.request) : {steps: row.values?.first ?? 8, twoPass: row.values?.second > 0,
            refine: row.values?.second || undefined, stepCache: stepCacheOf(row.values?.cache), upscale: row.values?.second ? upscaleOf(row.values?.size) : 2})}));
    const listed = frozen([...five.filter(tier => tier.name !== 'Set'), ...own, ...five.filter(tier => tier.name === 'Set')]);
    if (macLevels.has(levels)) macLevels.add(listed);
    return listed;
};
export const SAMPLING_EFFORTS_MAC = frozen(SAMPLING_EFFORTS);
macLevels.add(SAMPLING_EFFORTS_MAC);
// Earlier Max sampled 20 plain steps, on every platform.
export const legacyMaxEffort = (steps, twoPass, stepCache = null, levels = SAMPLING_EFFORTS) =>
    steps === 20 && !twoPass && stepCacheOf(stepCache) === null ? levels.find(tier => tier.name === 'Max') : undefined;
// Mac results made before the cache came: High was 16 steps without one.
export const legacyMacEffort = (steps, twoPass, stepCache = null, levels = SAMPLING_EFFORTS_MAC) =>
    steps === 16 && !twoPass && stepCacheOf(stepCache) === null ? levels.find(tier => tier.name === 'High') : undefined;

export const effortName = (t, tier) => t(tier.name, tier.zh);
export const STEP_CACHES = Object.freeze([null, 'easycache-av', 'fbcache']);
// The two-pass learned upscale factors (two_pass.SCALES); the `upscale_factor` widget holds them as text.
export const UPSCALE_FACTORS = Object.freeze([2, 1.5, 1.2]);

// The cache a `step_cache` value names; 'none', '' and a missing value sample in full.
export const stepCacheOf = value => (typeof value === 'string' && value && value !== 'none' ? value : null);
// The factor an `upscale_factor` value (or a result's sampling_plan.scale) names; anything else, or none, is 2.
export function upscaleOf(value) {
    const factor = typeof value === 'number' ? value : typeof value === 'string' && value.trim() ? Number(value) : NaN;
    return UPSCALE_FACTORS.includes(factor) ? factor : 2;
}

// The levels of the machine a capability grid describes: its own table when the
// grid lists one, else the Mac table on a Mac, else the default table.
export function effortsFrom(grid) {
    const base = grid?.machine?.system === 'Darwin' ? SAMPLING_EFFORTS_MAC : SAMPLING_EFFORTS;
    const tiers = grid?.tiers;
    if (!tiers || typeof tiers !== 'object') return base;
    const levels = frozen(base.map(tier => {
        const row = tiers[tier.name.toLowerCase()];
        if (!row || !Number.isInteger(row.steps) || typeof row.two_pass !== 'boolean') return tier;
        return {...tier, steps: row.steps, twoPass: row.two_pass,
            stepCache: 'step_cache' in row ? stepCacheOf(row.step_cache) : tier.stepCache,
            upscale: !row.two_pass ? 2 : 'upscale' in row ? upscaleOf(row.upscale) : tier.upscale};
    }));
    if (base === SAMPLING_EFFORTS_MAC) macLevels.add(levels);
    return levels;
}

// The level a plan matches, or undefined for custom steps; the upscale factor tells the
// two-pass levels apart (a single pass has none).
export function effortFor(steps, twoPass, refine, stepCache = null, levels = SAMPLING_EFFORTS, upscale = 2) {
    const cache = stepCacheOf(stepCache), factor = twoPass ? upscaleOf(upscale) : 2;
    // A level of the person's own, or one they changed, that is more than its numbers (another model, another attention), or that cannot be used now, is only
    // what is chosen by name: steps set by hand never come to it.
    return levels.find(tier => !tier.fast && !((tier.own || tier.changed) && (tier.asked || tier.lost || tier.unavailable)) && tier.steps === steps && tier.twoPass === twoPass && (!twoPass || refine === (tier.refine ?? 3))
        && tier.stepCache === cache && tier.upscale === factor)
        || legacyMaxEffort(steps, twoPass, cache, levels)
        || (macLevels.has(levels) ? legacyMacEffort(steps, twoPass, cache, levels) : undefined);
}

// The level a result's sampling_plan names. Results made with the earlier 8 + 2 default count as
// Light; `scale` (absent when 2) tells Light from Medium; an earlier Mac result of 16 steps is High.
export function resultEffort(plan) {
    const p = plan || {}, steps = p.base_steps, refine = p.enabled ? p.refine_steps : 0;
    return effortFor(steps, !!p.enabled, p.enabled && steps === 8 && refine === 2 ? 3 : refine, p.step_cache ?? null, SAMPLING_EFFORTS, p.scale ?? 2)
        || legacyMacEffort(steps, !!p.enabled, p.step_cache ?? null);
}

// The steps and factor switching two-pass leaves. Off from an 8-step first pass samples the
// Max plan including its cache; on from a single-pass level gives Light without a cache. Typed steps stay.
export function passSwitch(on, steps, refine, stepCache = null, levels = SAMPLING_EFFORTS) {
    const max = levels.find(tier => tier.name === 'Max');
    if (!on) return {steps: steps === 8 ? max?.steps ?? 20 : steps, refine, upscale: 2,
        stepCache: steps === 8 ? max?.stepCache ?? null : null};
    const light = levels.find(tier => tier.twoPass && tier.upscale === 2);
    return effortFor(steps, false, refine, stepCache, levels) && light
        ? {steps: light.steps, refine: 3, upscale: 2, stepCache: null}
        : {steps, refine, upscale: 2, stepCache: null};
}

// A continuation samples 8 + 3 in two passes: it keeps the factor of a two-pass level, else 2 (widget text).
export const continuationUpscale = (steps, twoPass, refine, stepCache, upscale, levels = SAMPLING_EFFORTS) =>
    String(effortFor(Number(steps), twoPass !== false, Number(refine), stepCache, levels, upscale)?.twoPass ? upscaleOf(upscale) : 2);

// What a part that goes on from a video, each part of one made in parts, or a video as long as only parts are, is made at: eight steps
// and a second pass whatever is chosen (comfy_continuation.part_steps). The level that is so is named; where the person gave that
// level other steps, or chose another second pass, its steps are said.
export function partWords(t, what, {steps = 8, twoPass = true, refine = 3, upscale = 2} = {}, levels = SAMPLING_EFFORTS) {
    const b = Number(steps) === 8 && twoPass !== false ? Number(refine) || 3 : 3, medium = upscaleOf(upscale) === 1.5;
    const tier = levels.find(row => row.name === (medium ? 'Medium' : 'Light')), values = {a: 8, b};
    if (tier?.changed || b !== 3) return what === 'continuation' ? t('An extended part takes {a} + {b} steps.', '接着生成用 {a} + {b} 步。', values)
        : what === 'long' ? t('A video this long takes {a} + {b} steps.', '这个时长用 {a} + {b} 步。', values)
        : t('Each part of a video made in parts takes {a} + {b} steps.', '分段生成时，每段用 {a} + {b} 步。', values);
    if (what === 'continuation') return medium ? t('An extended part uses the Medium level.', '接着生成使用标准档。') : t('An extended part uses the Light level.', '接着生成使用轻量档。');
    if (what === 'long') return medium ? t('A video this long uses the Medium level.', '这个时长使用标准档。') : t('A video this long uses the Light level.', '这个时长使用轻量档。');
    return medium ? t('Each part of a video made in parts uses the Medium level.', '分段生成时，每段使用标准档。') : t('Each part of a video made in parts uses the Light level.', '分段生成时，每段使用轻量档。');
}

// The level whose sampling table a plan needs, for naming a missing download (tiers.table_level):
// the exact level or legacy alias, else the first with those steps (16 is High, 20 is Max,
// Light for 8 + 3 whatever the factor).
export function tableLevel(steps, twoPass, refine, stepCache = null, upscale = 2) {
    return effortFor(steps, twoPass, refine, stepCache, SAMPLING_EFFORTS, upscale)
        || legacyMacEffort(steps, twoPass, stepCache) || SAMPLING_EFFORTS.find(tier => tier.steps === steps && tier.twoPass === twoPass && (!twoPass || refine === 3));
}

export function createSamplingEffort(t, {onChange, onPreview = () => {}, levels = SAMPLING_EFFORTS}) {
    let efforts = levels;
    const el = (tag, cls, text) => { const e = document.createElement(tag); e.className = cls; if (text) e.textContent = text; return e; };
    const element = el('div', 'fv-effort');
    const header = el('div', 'fv-effort-heading');
    const custom = el('span', 'fv-effort-custom', t('Custom', '自定义')); custom.hidden = true;
    const label = el('span', '', t('Quality', '质量'));
    const estimate = el('span', 'fv-effort-estimate');
    // The time alone, where the layout shows it on the Quality title's line (the Create panel's column, panel_shell.css):
    // the whole estimate (first-time setup, parts) is its hover card and stays in .fv-effort-estimate for readers.
    const time = el('span', 'fv-effort-time'); time.setAttribute('aria-hidden', 'true');
    const warning = el('div', 'fv-effort-warning'); warning.hidden = true; warning.setAttribute('aria-live', 'polite');
    // Ways out of what the warning says (the Fast level where a length does not fit): buttons under it.
    const ways = el('div', 'fv-effort-ways'); ways.hidden = true;
    // The names under the track show the level; the heading does not repeat it.
    header.append(label, custom, estimate, time);
    const rail = el('div', 'fv-effort-rail'); rail.tabIndex = 0;
    rail.setAttribute('role', 'slider'); rail.setAttribute('aria-label', label.textContent);
    rail.setAttribute('aria-valuemin', '0');
    rail.setAttribute('aria-orientation', 'horizontal');
    rail.dataset.fvTipName = t('Quality level', '质量档位'); rail.dataset.fvTipKey = '← →';
    rail.dataset.fvTipUse = t('More steps look finer and take longer', '步数越多越细，用时越长');
    // A thick track with the knob inside it; stops sit at the knob's centers.
    const track = el('span', 'fv-effort-track'); track.setAttribute('aria-hidden', 'true');
    const fill = el('span', 'fv-effort-fill'); track.append(fill);
    let stops = [], nameButtons = [], fastUse = '';
    const last = () => efforts.length - 1;
    const knob = el('span', 'fv-effort-knob'); track.append(knob); rail.append(track);
    knob.addEventListener('animationend', () => knob.classList.remove('fv-effort-pop'));
    const names = el('div', 'fv-effort-names');
    const nameUse = tier => tier.fast ? fastUse || t(...FAST_OPTION_TEXT) : tier.twoPass
        ? (tier.upscale < 2 ? t('{steps} + 3 steps from a larger first pass: more detail', '两遍 {steps} + 3 步，一采更大、细节更多', { steps: tier.steps })
            : efforts.some(level => level.fast) ? t('{steps} + 3 steps in two passes: quick', '两遍 {steps} + 3 步，速度较快', { steps: tier.steps })
            : t('{steps} + 3 steps in two passes: fastest', '两遍 {steps} + 3 步，最快', { steps: tier.steps }))
        : t('{steps} steps in one pass: finer, slower', '一遍 {steps} 步，更细也更慢', { steps: tier.steps });
    // One stop and one name per level; a machine's table can add the Fast level.
    function buildScale() {
        for (const stop of stops) stop.remove();
        stops = efforts.map((_, i) => { const stop = el('span', 'fv-effort-stop'); stop.style.setProperty('--fv-stop', i / last()); track.insertBefore(stop, knob); return stop; });
        names.replaceChildren();
        names.toggleAttribute('data-fast', efforts.some(tier => tier.fast));
        nameButtons = efforts.map((tier, i) => {
            const b = el('button', 'fv-effort-name', effortName(t, tier)); b.type = 'button'; b.tabIndex = -1;
            b.style.setProperty('--fv-stop', i / last());
            b.dataset.level = tier.name;  // the tooltip's words are found by level, whichever position it has
            b.dataset.fvTipName = effortName(t, tier);
            b.dataset.fvTipUse = nameUse(tier);
            if (tier.unavailable) {
                b.dataset.unavailable = 'true'; b.setAttribute('aria-disabled', 'true'); b.dataset.fvTipWhy = tier.unavailable;
                stops[i].dataset.unavailable = 'true';
            }
            b.onclick = () => { if (!disabled && pointer === null) commit(i); };
            b.onkeydown = nameKey;
            names.append(b); return b;
        });
        rail.setAttribute('aria-valuemax', String(last()));
        markKeys();
        fitNames();
    }
    // Every level's name whole, on one line, at its own letter spacing, in any language: measured, never set per language.
    // Under the track (names placed at their stops) the names keep 8 px between neighbours, the box the owner names
    // (growInto) widening for them, and a name at either end moves in only as far as keeps it 4 px inside the frame it is
    // drawn in; where the box cannot widen enough, every other name goes one line lower. Names in a strip of cells (the
    // Studio's three columns) are left to that layout.
    const NAME_GAP = 8, FRAME_EDGE = 4;
    let growBox = null, onFitted = () => {}, fitting = false;
    const shown = () => nameButtons.length > 0 && names.isConnected && names.getClientRects?.().length > 0 && names.clientWidth > 0;
    function frameOf(node) {
        for (let e = node.parentElement; e && e !== document.body; e = e.parentElement) {
            const st = getComputedStyle(e);
            if (parseFloat(st.borderLeftWidth) > 0 || parseFloat(st.borderRightWidth) > 0 || st.overflowX !== 'visible'
                || !/rgba\(0, 0, 0, 0\)|transparent/.test(st.backgroundColor) || st.backgroundImage !== 'none') return e;
        }
        return document.documentElement;
    }
    // Each fit starts from nothing fitted: the same control can move between a strip and a track (the Edit view borrows
    // the Studio's), and a wider window gives the room back.
    function unfit() {
        delete names.dataset.fvStagger; names.style.removeProperty('height');
        for (const b of nameButtons) for (const property of ['top', '--fv-name-shift']) b.style.removeProperty(property);
        growBox?.style.removeProperty('width');
    }
    function fitTrack() {
        // In layout pixels (offsets and resolved positions), which a panel's opening transition (a slight scale) leaves alone.
        const frame = frameOf(names);
        const rowLeft = () => { let x = 0; for (let e = names; e && e !== frame; e = e.offsetParent) x += e.offsetLeft + (e === names ? 0 : e.clientLeft); return x; };
        const edges = () => {
            const x = rowLeft(), inner = frame.clientWidth;
            return nameButtons.map(b => { const centre = x + parseFloat(getComputedStyle(b).left), half = b.offsetWidth / 2;
                return {centre, half, shift: centre - half < FRAME_EDGE ? FRAME_EDGE - (centre - half) : centre + half > inner - FRAME_EDGE ? inner - FRAME_EDGE - (centre + half) : 0}; });
        };
        const box = growBox?.contains(names) ? growBox : null;   // only the box the names are shown in widens
        if (nameButtons.length > 1) {
            const at = edges(), pitch = at[1].centre - at[0].centre;
            let need = pitch;
            for (let i = 0; i + 1 < at.length; i++) need = Math.max(need, at[i].half + at[i + 1].half + NAME_GAP - (at[i + 1].shift - at[i].shift));
            const lack = (need - pitch) * (nameButtons.length - 1);
            if (box && lack > .05) box.style.width = `${Math.ceil(box.offsetWidth + lack)}px`;
        }
        const at = edges();
        at.forEach(({shift}, i) => { if (Math.abs(shift) > .05) nameButtons[i].style.setProperty('--fv-name-shift', `${shift.toFixed(1)}px`); });
        // A box that cannot widen enough (a panel as wide as the window): the second and fourth names go one line lower, each
        // still at its stop, so that the names on each line keep their 8 px. The row is one line taller.
        const gap = i => (at[i + 1].centre + at[i + 1].shift - at[i + 1].half) - (at[i].centre + at[i].shift + at[i].half);
        if (at.some((_, i) => i + 1 < at.length && gap(i) < NAME_GAP - .5)) {
            const line = names.clientHeight;
            names.dataset.fvStagger = ''; names.style.height = `${line * 2}px`;
            nameButtons.forEach((b, i) => { if (i % 2) b.style.top = `${line}px`; });
        }
    }
    function fitNames() {
        if (fitting || !shown()) return;
        fitting = true;
        // Measured as the chosen name is drawn (bolder, so wider) for every name, so that choosing another level never takes
        // the room the fit left: set and given back in this one step, so nothing is drawn in between.
        const chosen = nameButtons.map(b => b.hasAttribute('data-active'));
        try {
            unfit(); for (const b of nameButtons) b.setAttribute('data-active', '');
            if (getComputedStyle(nameButtons[0]).position === 'absolute') fitTrack();
        } finally { nameButtons.forEach((b, i) => b.toggleAttribute('data-active', chosen[i])); fitting = false; }
        onFitted();
    }
    // Measured again when the names' row changes size (its stylesheet arriving, a narrower window), after this frame so
    // that a box it widens is not measured mid-change, and once the interface's font has loaded.
    let pending = 0;
    const namesObserver = typeof ResizeObserver === 'function' ? new ResizeObserver(() => { cancelAnimationFrame(pending); pending = requestAnimationFrame(() => { pending = 0; fitNames(); }); }) : null;
    namesObserver?.observe(names); document.fonts?.ready?.then(fitNames);
    element.append(header, warning, ways, rail, names);
    let selected = 0, disabled = false, pointer = null, draft = 0, previewed = -1, currentSteps = 8, currentRefine = 3, twoPass = true, stepCache = null, upscale = 2, reason = '', fastNow = false, namesAsKeys = false, marked = false;
    let unavailableShown = '';  // the warning line holds a greyed level's reason (cleared when a level is chosen)
    buildScale();
    function paint(position) {
        element.style.setProperty('--fv-position', position / last());
        const index = Math.round(position), tier = efforts[index];
        nameButtons.forEach((b, i) => b.toggleAttribute('data-active', i === index));
        stops.forEach((stop, i) => stop.toggleAttribute('data-filled', i <= position + .01));
        rail.setAttribute('aria-valuenow', String(index));
        rail.setAttribute('aria-valuetext', tier.fast ? effortName(t, tier) : `${effortName(t, tier)}, ${stepsWords(t, tier.steps, tier.twoPass, 3)}`);
        markKeys();
    }
    // Where the three-column layout shows the four names as the control (useNames), they are the control for the keyboard and
    // for assistive technology too: a radio group with one tab stop, on the level in use, and the rail (which is not seen
    // there) stays out of the tab order and the accessibility tree. Anywhere else the rail is the slider and the names are
    // only its labels, out of the tab order.
    // A greyed level keeps its own reason in the tooltip's why line (withFastLevel's unavailable); a closed control's
    // reason, when there is one, stands for every level.
    const ownWhy = (b, i, why = '') => { const own = why || efforts[i]?.unavailable || ''; if (own) b.dataset.fvTipWhy = own; else delete b.dataset.fvTipWhy; };
    function markKeys() {
        rail.tabIndex = disabled || namesAsKeys ? -1 : 0;
        if (!namesAsKeys) {
            if (!marked) return;
            marked = false;
            rail.removeAttribute('aria-hidden'); names.removeAttribute('role'); names.removeAttribute('aria-label'); names.removeAttribute('aria-description');
            nameButtons.forEach((b, i) => { b.removeAttribute('role'); b.removeAttribute('aria-checked'); delete b.dataset.fvTipFocus; ownWhy(b, i); b.tabIndex = -1; });
            return;
        }
        marked = true;
        rail.setAttribute('aria-hidden', 'true'); names.setAttribute('role', 'radiogroup'); names.setAttribute('aria-label', label.textContent);
        // The slider that says why the control is closed is not there for the pointer or the reader: the levels and the group say it.
        const why = disabled ? reason || t('Controlled by connected nodes.', '由连接的节点控制。') : '';
        if (why) names.setAttribute('aria-description', why); else names.removeAttribute('aria-description');
        nameButtons.forEach((b, i) => ownWhy(b, i, why));
        const inUse = element.dataset.custom !== 'true';
        // The arrows move through the group: a card at every press would cover the estimate, so the tip is for the pointer only.
        nameButtons.forEach((b, i) => { b.setAttribute('role', 'radio'); b.setAttribute('aria-checked', String(inUse && i === selected)); b.dataset.fvTipFocus = 'off'; b.tabIndex = i === selected ? 0 : -1; });
    }
    function position(event) {
        const box = rail.getBoundingClientRect();
        // The knob's center travels between 18 px from either end (4 px inset, 28 px knob).
        return Math.max(0, Math.min(last(), (event.clientX - box.left - 18) / (box.width - 36) * last()));
    }
    // A drag tells the caller the level under the knob when it changes, not on every move.
    function preview(position) {
        const index = Math.round(position);
        if (index !== previewed) { previewed = index; onPreview(efforts[index]); }
    }
    function commit(index) {
        if (efforts[index]?.unavailable) {
            // A greyed level is not chosen: the knob stays and the warning line says why (read out by screen readers).
            onPreview(null);  // a drag that pointed at it put the estimate away; the caller shows the current one again
            unavailableShown = efforts[index].unavailable;
            warning.textContent = unavailableShown; warning.hidden = false;
            paint(selected);
            return;
        }
        if (unavailableShown && warning.textContent === unavailableShown) { warning.textContent = ''; warning.hidden = true; }
        unavailableShown = '';
        selected = index; custom.hidden = true; delete element.dataset.custom;
        paint(index); onChange(efforts[index]);
        knob.classList.remove('fv-effort-pop'); void knob.offsetWidth; knob.classList.add('fv-effort-pop');
    }
    function cancel() {
        const id = pointer; pointer = null; delete rail.dataset.dragging;
        if (id !== null && rail.hasPointerCapture(id)) rail.releasePointerCapture(id);
        update({baseSteps: currentSteps, refineSteps: currentRefine, twoPass, stepCache, upscale, disabled, reason, fast: fastNow});
        onPreview(null);
    }
    rail.onpointerdown = event => {
        delete rail.dataset.keyboard;  // The focus ring is for keyboard use only.
        if (disabled || event.button !== 0 || pointer !== null) return;
        event.preventDefault(); rail.focus({preventScroll: true, focusVisible: false}); pointer = event.pointerId;
        rail.setPointerCapture(pointer); rail.dataset.dragging = 'true';
        previewed = -1; draft = position(event); paint(draft); preview(draft);
    };
    rail.onpointermove = event => {
        if (event.pointerId !== pointer) return;
        draft = position(event); paint(draft); preview(draft);
    };
    rail.onpointerup = event => {
        if (event.pointerId !== pointer) return;
        draft = position(event); pointer = null; delete rail.dataset.dragging;
        rail.releasePointerCapture(event.pointerId); commit(Math.round(draft));
    };
    rail.onpointercancel = cancel;
    rail.onlostpointercapture = () => { if (pointer !== null) cancel(); };
    rail.onblur = () => { if (pointer !== null) cancel(); };
    rail.onkeydown = event => {
        rail.dataset.keyboard = 'true';
        if (event.key === 'Escape' && pointer !== null) { event.preventDefault(); event.stopPropagation(); cancel(); return; }
        if (disabled || pointer !== null) return;
        const next = levelKey(event.key);
        if (next === undefined) return;
        event.preventDefault(); commit(next);
    };
    // The level a key moves to (undefined for any other key). The slider: Right and Up one level up, Left and Down one down,
    // stopping at the ends. The radio group of names: Right and Down the next, Left and Up the previous, round the ends (as a
    // radio group does, and as the second-pass choice beside it). Home and End go to the ends in both.
    function levelKey(key, radio = false) {
        if (key === 'Home') return 0;
        if (key === 'End') return last();
        const step = (radio ? {ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1} : {ArrowRight: 1, ArrowUp: 1, ArrowLeft: -1, ArrowDown: -1})[key];
        if (step === undefined) return undefined;
        const next = selected + step;
        return radio ? (next + efforts.length) % efforts.length : Math.max(0, Math.min(last(), next));
    }
    function nameKey(event) {
        if (!namesAsKeys || disabled || pointer !== null || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
        const next = levelKey(event.key, true);
        if (next === undefined) return;
        event.preventDefault(); commit(next); nameButtons[selected]?.focus();
    }
    function update(state) {
        currentSteps = Number(state.baseSteps); currentRefine = Number(state.refineSteps);
        twoPass = state.twoPass; stepCache = stepCacheOf(state.stepCache); upscale = upscaleOf(state.upscale); disabled = state.disabled; reason = state.reason || ''; fastNow = Boolean(state.fast);
        markKeys(); rail.setAttribute('aria-disabled', String(disabled));
        element.dataset.disabled = String(disabled);
        if (pointer !== null) return;
        const level = (fastNow && efforts.find(tier => tier.fast && !tier.unavailable)) || effortFor(currentSteps, twoPass, currentRefine, stepCache, efforts, upscale);
        // Custom steps sit at the nearest level, preferring one with the same pass count.
        const distance = v => Math.abs(v.steps - currentSteps) * 2 + (v.twoPass !== twoPass);
        const plain = efforts.filter(tier => !tier.fast);
        selected = efforts.indexOf(level || plain.reduce((best, v) => distance(v) < distance(best) ? v : best));
        const isCustom = !level;
        element.dataset.custom = String(isCustom); custom.hidden = !isCustom;
        paint(selected);
        if (isCustom) nameButtons.forEach(b => b.removeAttribute('data-active'));  // No level is highlighted for custom steps.
        if (isCustom) rail.setAttribute('aria-valuetext', `${t('Custom', '自定义')} · ${stepsWords(t, currentSteps, twoPass, currentRefine)}`);
        rail.title = disabled ? reason || t('Controlled by connected nodes.', '由连接的节点控制。')
            : t('Same model. Higher effort uses more sampling steps; results vary by scene.', '使用同一模型，提高档位会增加采样步数；效果因场景而异。');
        if (disabled) rail.dataset.fvTipWhy = reason || t('Set by connected nodes', '由连接的节点决定'); else delete rail.dataset.fvTipWhy;
        for (const name of nameButtons) { name.disabled = disabled; name.title = ''; }
    }
    // The machine's own table (effortsFrom); the names stay, the plans follow the machine.
    function setLevels(next) {
        const same = (a, b) => a.steps === b.steps && a.twoPass === b.twoPass && a.stepCache === b.stepCache && a.upscale === b.upscale
            && (a.unavailable || '') === (b.unavailable || '');
        if (!next || (next.length === efforts.length && macLevels.has(next) === macLevels.has(efforts)
            && next.every((tier, i) => same(tier, efforts[i])))) return;
        const rebuilt = next.length !== efforts.length || next.some((tier, i) => (tier.unavailable || '') !== (efforts[i]?.unavailable || ''));
        efforts = next;
        if (rebuilt) buildScale();
        update({baseSteps: currentSteps, refineSteps: currentRefine, twoPass, stepCache, upscale, disabled, reason, fast: fastNow});
    }
    // What the Fast level's option says: its download while the files are missing.
    function setFastUse(text) { fastUse = text || ''; efforts.forEach((tier, i) => { if (tier.fast) nameButtons[i].dataset.fvTipUse = nameUse(tier); }); }
    // The box that widens for the names (the panel they are shown in), and what to do once they are fitted (place it again).
    function growInto(box, then = () => {}) { growBox = box || null; onFitted = then; fitNames(); }
    function dispose() { cancel(); namesObserver?.disconnect(); if (pending) cancelAnimationFrame(pending); }
    return {element, update, setLevels, setFastUse, growInto, fitNames, levels: () => efforts, useNames(on) { namesAsKeys = Boolean(on); markKeys(); }, setWarning(text) { warning.textContent = text; warning.hidden = !text; },
        setWays(list = []) {
            ways.replaceChildren(...list.map(way => { const b = el('button', 'fv-effort-way', way.label); b.type = 'button'; b.dataset.way = way.id; b.onclick = way.run; return b; }));
            ways.hidden = !list.length;
        },
        // `short`: the time alone (the whole text when not given); `busy`: an estimate is on its way (a short placeholder).
        setEstimate(text, title = '', parts = 0, {short = text, busy = false} = {}) {
            // `title` (what the estimate leaves out, such as a prompt rewrite) is the page's hover card, never a native one.
            estimate.textContent = text; if (parts > 1) estimate.dataset.parts = String(parts); else delete estimate.dataset.parts;
            const tip = (node, use) => { if (use) { node.dataset.fvTipName = t('Generation time', '生成耗时'); node.dataset.fvTipUse = use; } else { delete node.dataset.fvTipName; delete node.dataset.fvTipUse; } };
            tip(estimate, title ? [text, title].filter(Boolean).join(' · ') : '');
            time.textContent = busy ? '' : short;
            if (busy) time.dataset.busy = 'true'; else delete time.dataset.busy;
            const whole = busy ? t('Estimating time…', '正在估算用时…') : [text, title].filter(Boolean).join(' · ');
            tip(time, whole && (busy || whole !== short) ? whole : '');
        }, dispose};
}

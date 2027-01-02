// Fonts for text that FreeVideo draws into pictures and videos (the image editor's text
// layers, the share card): open-source faces that ship with FreeVideo in web/fonts, built
// by scripts/build_web_fonts.py. A font installed on the computer is never used for them:
// each stack ends with FreeVideo Box, whose one glyph, a box, stands for every character,
// so a character none of the bundled fonts has shows a box instead of a system font.
const FAMILIES = {
    sans: {family: 'FreeVideo Sans SC', files: {400: 'FreeVideoSansSC-Regular.woff2', 700: 'FreeVideoSansSC-Bold.woff2'}},
    serif: {family: 'FreeVideo Serif SC', files: {400: 'FreeVideoSerifSC-Regular.woff2', 700: 'FreeVideoSerifSC-Bold.woff2'}},
    // LXGW WenKai has no bold: its Medium is the heavier face, served as weight 700.
    kai: {family: 'FreeVideo Kai SC', files: {400: 'FreeVideoKaiSC-Regular.woff2', 700: 'FreeVideoKaiSC-Medium.woff2'}},
    mono: {family: 'FreeVideo Mono SC', files: {400: 'FreeVideoMonoSC-Regular.woff2', 700: 'FreeVideoMonoSC-Bold.woff2'}},
};
// Regular-only faces for the scripts the Chinese faces lack: Traditional Chinese characters,
// Hangul, Vietnamese, Arabic and Persian, Thai, Devanagari, and Japanese kanji with signs such as €. They follow the sans in a stack, and
// registering only weight 400 lets the browser synthesize their bold. In the Kai stack the same files
// are registered a second time for every weight, so the browser draws them as they are: Kai's own bold is
// only its Medium, and a synthesized bold on these characters would make one line half heavy and half thin.
// Video text and subtitles ('alone' stacks) are drawn character by character, by the page and by the export alike: they take these
// too, as the Kai stack does (the export has no synthesized bold), but not the `shaped` ones, whose letters change by their neighbours.
const EXTRA = [
    {family: 'FreeVideo Sans TC', file: 'FreeVideoSansTC-Regular.woff2'},
    {family: 'FreeVideo Sans KR', file: 'FreeVideoSansKR-Regular.woff2'},
    {family: 'FreeVideo Sans Vietnamese', file: 'FreeVideoSansVietnamese-Regular.woff2'},
    {family: 'FreeVideo Sans Arabic', file: 'FreeVideoSansArabic-Regular.woff2', shaped: true},
    {family: 'FreeVideo Sans Thai', file: 'FreeVideoSansThai-Regular.woff2'},
    {family: 'FreeVideo Sans Devanagari', file: 'FreeVideoSansDevanagari-Regular.woff2', shaped: true},
    {family: 'FreeVideo Sans JP', file: 'FreeVideoSansJP-Regular.woff2'},
];
// One face for every weight, so a bold line never gets a synthesized bold box.
const BOX = {family: 'FreeVideo Box', file: 'FreeVideoBox.woff2', weights: '100 900'};
export const FONT_KEYS = Object.keys(FAMILIES);
export const FONT_WEIGHTS = [400, 700];

const key = name => FAMILIES[name] ? name : 'sans';
// The bundled weight nearest to the one asked for.
export const fontWeight = weight => Number(weight) >= 550 ? 700 : 400;
export function fontFamily(name) { return FAMILIES[key(name)].family; }
// The faces of the other scripts a family's stack takes: bold synthesized, except in the Kai stack.
const extraFor = (k, alone = false) => k === 'kai' || alone
    ? EXTRA.filter(extra => !alone || !extra.shaped).map(extra => ({family: `${extra.family} (Kai)`, file: extra.file, weights: '100 900'}))
    : EXTRA.map(extra => ({family: extra.family, file: extra.file, weights: '400'}));
// The CSS font list for a family: itself, the sans for what it lacks, the faces for other scripts, then the box.
// Alone (video text), without the faces that cannot be drawn character by character: what is missing then shows as the box.
export function fontStack(name, {alone = false} = {}) {
    const k = key(name), names = [FAMILIES[k].family];
    if (k !== 'sans') names.push(FAMILIES.sans.family);
    names.push(...extraFor(k, alone).map(extra => extra.family));
    names.push(BOX.family);
    return names.map(family => `"${family}"`).join(',');
}
export const fontCSS = (name, weight, size, options) => `${fontWeight(weight)} ${size}px ${fontStack(name, options)}`;

// Where the font files are: beside this module on the ComfyUI pages; the /app page, whose modules are bundled elsewhere,
// names its folder in its head (<meta name="freevideo-fonts" content="/app/fonts/">). The module's own address is
// read through a variable, so a bundler does not take the files for its assets and copy them.
const HERE = import.meta.url;
export function fontURL(file, doc = globalThis.document) {
    const named = doc?.querySelector?.('meta[name="freevideo-fonts"]')?.getAttribute('content');
    return new URL(file, named ? new URL(named, doc.baseURI || globalThis.location?.href) : new URL('fonts/', HERE)).href;
}

const faces = new Map(), ready = new Set(), failed = new Set();
function face(family, file, weight, descriptor = String(weight)) {
    const id = `${family}@${weight}`;
    if (!faces.has(id)) {
        const url = fontURL(file);
        const font = new FontFace(family, `url("${url}") format("woff2")`, {weight: descriptor, style: 'normal', display: 'block'});
        document.fonts.add(font);
        // A face that failed to load is tried again next time.
        faces.set(id, font.load().then(() => { ready.add(id); }, error => { faces.delete(id); document.fonts.delete(font); throw error; }));
    }
    return faces.get(id);
}
// The faces of the other scripts are loaded with every family; one that fails to load shows its
// characters as the box and does not hold up the rest.
const loadExtra = k => extraFor(k).map(extra => face(extra.family, extra.file, 400, extra.weights).catch(error => { failed.add(`${extra.family}@400`); console.warn('FreeVideo text font unavailable.', error); }));
// Load what drawing a family at a weight needs: that face, the sans fallback at the same weight, the other scripts and the box.
export function loadFont(name, weight = 400) {
    const k = key(name), w = fontWeight(weight), loads = [face(FAMILIES[k].family, FAMILIES[k].files[w], w), face(BOX.family, BOX.file, 400, BOX.weights), ...loadExtra(k)];
    if (k !== 'sans') loads.push(face(FAMILIES.sans.family, FAMILIES.sans.files[w], w));
    return Promise.all(loads);
}
// Whether a family at a weight is ready to draw now (measuring before that would use other metrics).
export function fontLoaded(name, weight = 400) {
    const k = key(name), w = fontWeight(weight);
    return ready.has(`${FAMILIES[k].family}@${w}`) && ready.has(`${BOX.family}@400`)
        && (k === 'sans' || ready.has(`${FAMILIES.sans.family}@${w}`))
        && extraFor(k).every(extra => ready.has(`${extra.family}@400`) || failed.has(`${extra.family}@400`));
}
export const loadFonts = pairs => Promise.all(pairs.map(([name, weight]) => loadFont(name, weight)));

// Text tables that hold English and Chinese as two matching trees, {en: …, zh: …}: a text, a list of texts, or an object
// of them (the tutorial, the tour cards). A table marked with a line "// i18n-table" is collected for the language files
// by scripts/i18n_extract.py, which fails when its two trees do not match.
import * as i18n from './i18n.js';

const walk = (en, zh, t) => typeof en === 'string' ? t(en, typeof zh === 'string' ? zh : en)
    : Array.isArray(en) ? en.map((item, i) => walk(item, zh?.[i], t))
    : en && typeof en === 'object' ? Object.fromEntries(Object.entries(en).map(([key, item]) => [key, walk(item, zh?.[key], t)])) : en;

// The same tree in the page's language: each text is t(en, zh). Nothing there: ''.
export const localized = (value, t) => walk(value?.en, value?.zh, t) ?? '';

// A sentence the engine sends in both languages. One with a value in it (an error's name) also comes with message_key: the
// pair the language files hold, and the value apart. Nothing sent: ''.
export const engineSaid = (said, t) => said?.message_key ? t(said.message_key.en, said.message_key.zh, {error: said.message_key.error})
    : localized({en: said?.message_en || '', zh: said?.message_zh || said?.message_en || ''}, t);

// An example's prompt: what the models read and people may edit, so it is not translated. Chinese on a Chinese page
// (in Traditional characters on a Traditional one), English on every other. cn: what the caller read, as isChinese().
// On a Traditional page the language file's own words for the example come first (the same key as t(en, zh): converted
// and then reviewed, scripts/i18n_hant.py); an example the file does not hold is converted character by character.
// language, catalog: the page's, unless a caller (a test) names others.
export function promptText(pair, cn = i18n.isChinese(), {language = i18n.LANGUAGE, catalog = i18n.CATALOG} = {}) {
    const [en, zh] = Array.isArray(pair) ? pair : [pair?.en, pair?.zh];
    if (!cn || !zh) return en ?? '';
    if (!/^zh-hant/i.test(language || '')) return zh;
    const held = key => catalog && Object.prototype.hasOwnProperty.call(catalog, key) && typeof catalog[key] === 'string' ? catalog[key] : null;
    const own = en ? held(en + i18n.KEY_SEPARATOR + zh) ?? held(en) : null;
    if (own) return own;
    return i18n.fromSimplified ? i18n.fromSimplified(catalog, zh) : zh;
}

// The English texts a shown text can stand for on a page of a language file (a label is matched against patterns written
// for English and Chinese); none on an English or a Chinese page.
let meanings = null;
export function englishOf(text, catalog = i18n.CATALOG) {
    if (!catalog || !text) return [];
    if (!meanings || meanings.catalog !== catalog) {
        const map = new Map();
        for (const [key, shown] of Object.entries(catalog)) if (key !== '_meta' && typeof shown === 'string') {
            const english = key.split(i18n.KEY_SEPARATOR)[0], list = map.get(shown);
            if (!list) map.set(shown, [english]); else if (!list.includes(english)) list.push(english);
        }
        meanings = {catalog, map};
    }
    return meanings.map.get(text) || [];
}

// The page's language as an element's lang attribute: the browser picks its characters' shapes by it.
export const pageLang = i18n.pageLanguage;

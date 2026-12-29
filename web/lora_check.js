// What the LoRA check found, as words for the row; the check itself is /freevideo/lora/check.
import { translatorFor } from './i18n.js';
const FAMILIES = {wan: true, hunyuan: true, ltx: true, sd: true, llm: true, moss: true};
const size = shape => Array.isArray(shape) ? shape.join('×') : '';

/** Row notice: partial application has no details; unusable files keep their explanation. */
export function describeVerdict(verdict, t) {
    if (!verdict) return null;
    if (verdict.usable !== false) return verdict.usable === true && verdict.precision === 'int8' && verdict.partial > 0
        ? {partial: true, reason: t('Partly applied', '此 LoRA 部分生效')} : null;
    const family = FAMILIES[verdict.family];
    let reason;
    if (verdict.reason === 'unreadable') reason = t('the file could not be read. It may be incomplete; download it again.', '文件无法读取，可能未下载完整，请重新下载');
    else if (verdict.reason === 'missing') return {reason: t('the file is not in the loras folder. It may have been removed or renamed. Choose another LoRA or remove this one.',
        '文件不在 loras 文件夹里，可能已被移除或改名。请选择其他 LoRA，或移除这一项。'), lines: [], missing: true};
    else if (verdict.reason === 'int8-unmergeable') reason = t('This LoRA cannot be used', '此 LoRA 无法使用');
    else if (verdict.reason === 'format') reason = t('not a LoRA file FreeVideo can read', '不是 FreeVideo 能读取的 LoRA 文件');
    else if (verdict.reason === 'shape') reason = t('does not match the current model', '和当前模型的结构不匹配');
    else if (verdict.reason === 'acceleration') reason = t('an acceleration LoRA made for the original model. The FreeVideo model is already accelerated and does not need one',
        '这是为原版模型制作的加速 LoRA。FreeVideo 的模型已经加速，无需此类 LoRA');
    else if (verdict.reason === 'alpha') reason = t('the file stores one alpha value but its layers have different ranks, so the scale of each layer cannot be determined',
        '文件只记录了一个 alpha 值，而各层的 rank 不同，无法确定每层的缩放比例');
    // The model family it was made for stays out of the interface (it is in the report draft below).
    else reason = family ? t('made for another model', '这是为其他模型制作的 LoRA') : t('not made for the FreeVideo model', '不适用于 FreeVideo 的模型');
    const summary = verdict.summary || {};
    const lines = [];
    if (verdict.reason === 'shape') {
        const where = Number.isInteger(verdict.block) ? t('Layer {block}: ', '第 {block} 层：', { block: verdict.block }) : '';
        lines.push(where + t('expected {expected}, file has {actual}', '期望 {expected}，文件是 {actual}', { expected: size(verdict.expected), actual: size(verdict.actual) }));
    }
    if (verdict.layer) lines.push(t('Layer: ', '层：') + verdict.layer);
    if (Array.isArray(verdict.ranks) && verdict.ranks.length) lines.push(t('Ranks: ', 'Rank：') + verdict.ranks.join(', '));
    if (verdict.count > 1) lines.push(t('{count} layers do not match', '共 {count} 层不匹配', { count: verdict.count }));
    if (Number.isInteger(summary.keys)) lines.push(t('{keys} tensors', '共 {keys} 个张量', { keys: summary.keys }));
    for (const [key, shape] of summary.first || []) lines.push(`${key}  ${size(shape)}`);
    for (const [key, value] of Object.entries(summary.base || {})) lines.push(`${key}: ${value}`);
    return {reason, lines};
}

// A prefilled issue is public. Names a person chose (the file, its folders, a trainer's adapter name, a model path
// in the metadata) stay on this computer; the SHA-256 prefix, size, architecture and rank say which file it is.
const IDENTIFY_MS = 20000;
const PLACEHOLDER = '<LoRA file>';
// Metadata fields that name an architecture, and the only form of value taken from each. Free text such as
// base_model is left out.
const ARCHITECTURE = {'modelspec.architecture': /^[A-Za-z0-9._-]{1,60}(\/(lora|lycoris|loha|lokr))?$/i,
    ss_base_model_version: /^[A-Za-z0-9._-]{1,60}$/, ss_network_module: /^[A-Za-z0-9_.]{1,60}$/};
// File names that are also words of tensor names: removing them would blank the layers the report is about.
const COMMON = /^(lora|lycoris|adapter|adapter_model|pytorch_lora_weights|model|unet|transformer|diffusion_model|blocks|default|weights?)$/i;

function tensorName(key, name) {
    if (typeof key !== 'string') return key;
    let clean = key.replace(/\b(lora_A|lora_B|lora_down|lora_up|lora_embedding_A|lora_embedding_B|lora_magnitude_vector)\.(?!(?:weight|default)(?:\.|$))[^.]+/g, '$1.<name>')
        .split('.').map(part => /^[A-Za-z0-9_<>-]*$/.test(part) ? part : '<name>').join('.');
    for (const part of String(name).split(/[\\/]/)) {
        const word = part.replace(/\.[A-Za-z0-9]+$/, '');
        // A tool that names tensors after the file writes its spaces and dashes as it likes ("Alice face", "Alice_face").
        const loose = word.split(/[\s_.-]+/).filter(Boolean).map(piece => piece.replace(/[$()*+?[\\\]^{|}]/g, '\\$&')).join('[\\s_.-]*');
        if (word.length >= 4 && !COMMON.test(word) && loose) clean = clean.replace(new RegExp(loose, 'gi'), '<name>');
    }
    return clean;
}

/** The text and header summary for a prefilled issue; never the file, its name or its path. */
export function feedbackDraft(name, verdict, described, t = translatorFor(null, false)) {
    const summary = verdict.summary || {}, file = verdict.file || {};
    const sha = /^[0-9a-f]{12}$/.test(file.sha256) ? file.sha256 : '';
    const base = Object.fromEntries(Object.entries(summary.base || {}).filter(([key, value]) => ARCHITECTURE[key]?.test(value)));
    const architecture = [...new Set([verdict.family, base['modelspec.architecture'], base.ss_base_model_version].filter(Boolean))];
    const ranks = summary.ranks?.length ? summary.ranks : verdict.ranks || [];
    const extension = String(name).match(/\.(safetensors|ckpt|pt|bin)$/i)?.[0] || '';
    const text = ['FreeVideo marked this LoRA as unusable. The verdict is reported as a misjudgment.', `File: ${PLACEHOLDER}${extension}`,
        sha && `SHA-256: ${sha}`, Number.isInteger(file.bytes) && `Size: ${file.bytes} bytes`,
        architecture.length && `Architecture: ${architecture.join(', ')}`, ranks.length && `Rank: ${ranks.join(', ')}`,
        `Check result: ${verdict.reason || 'unknown'}${verdict.family ? ` (${verdict.family})` : ''}${described ? `, ${described.reason}` : ''}`]
        .filter(Boolean).join('\n');
    const diagnostics = JSON.stringify({check: {reason: verdict.reason, family: verdict.family, layer: tensorName(verdict.layer, name),
        block: verdict.block, expected: verdict.expected, actual: verdict.actual, count: verdict.count, ranks: verdict.ranks},
        header: {keys: summary.keys, first: summary.first?.map(([key, shape]) => [tensorName(key, name), shape]), base}});
    const title = t('[Feedback] LoRA compatibility misjudged: ', '[Feedback] LoRA 兼容判断有误：') + PLACEHOLDER + (sha ? ` ${sha}` : '');
    return {title, text, diagnostics};
}

/** For the report button, once its details are open: asks for the file's size and hash. Hashing reads the whole
 * file, so the list check does not ask. The button waits for the answer; without one the report goes without them. */
export async function identify(fetchApi, name, verdict, button, limit = IDENTIFY_MS) {
    if (verdict.file) return;
    button.disabled = true;
    // A server that is busy or a slow disk must not leave the button grey: after the limit the report goes without them.
    const stop = new AbortController();
    let timer;
    const late = new Promise(resolve => { timer = setTimeout(() => { stop.abort(); resolve(null); }, limit); });
    const asked = (async () => {
        const response = await fetchApi('/freevideo/lora/check?' + new URLSearchParams({name, identity: '1'}), {cache: 'no-store', signal: stop.signal});
        return response.ok ? await response.json() : null;
    })();
    try {
        const answer = await Promise.race([asked, late]);
        if (answer?.file) verdict.file = answer.file;
    } catch { /* the report still opens */ }
    clearTimeout(timer);
    button.disabled = false;
}

/** Verdicts by name. Refresh also checks the currently installed model; failures say nothing. */
export function createVerdicts(fetchApi, {kind = null} = {}) {
    let known = new Map(), pending = new Map();
    return {
        peek: name => known.get(name),
        clear() { known = new Map(); pending = new Map(); },
        async get(name, {refresh = false} = {}) {
            if (!refresh && known.has(name)) return known.get(name);
            if (!pending.has(name)) {
                const mine = pending, request = (async () => {
                    try {
                        const response = await fetchApi('/freevideo/lora/check?' + new URLSearchParams(kind ? {name, kind} : {name}), {cache: 'no-store'});
                        const verdict = response.ok ? await response.json() : null;
                        if (mine !== pending) return null;
                        if (verdict && typeof verdict.usable === 'boolean') known.set(name, verdict);
                        return verdict;
                    } catch { return null; }
                    finally { mine.delete(name); }
                })();
                pending.set(name, request);
            }
            return pending.get(name);
        },
    };
}

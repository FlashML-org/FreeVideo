// What a list calls a request that is still waiting. A prompt written for the model is not a name: the box as typed, and
// the sentence a rewrite was made from, travel in the workflow sent along. The saved video is named the same way
// (freevideo_engine/comfy_library.py typed_prompt, which says what each pattern is for).
// The definitions as cast_mention.js and agent/drama.py write them.
const FRONT = '^\\s*(?:[^\\n]{1,400}?, )??(?:body_swap:\\s*)?';
export const WRITTEN_OUT = new RegExp(FRONT + '(?:subject_definitions: <Subject 1> is '
    + '(?:(?!\\s(?:summary|retention_analysis|detailed_description|integrated_multimodal_description):)[\\s\\S])*?'
    + '(?:<Picture \\d+> shows? its appearance[.;]|<Audio \\d+> is its voice\\.)'
    + '|(?:setting|prop): [\\s\\S]*?<Picture \\d+> shows the (?:place|object)\\.)');
// A rewrite in its sections, to the last one. The search keeps a prompt on one line, where a space is what is left
// between two sections.
const sections = gap => new RegExp(FRONT + '(?:subject_definitions:[\\s\\S]*?' + gap + ')?'
    + '(?:integrated_multimodal_description:|(?:summary:[\\s\\S]*?' + gap + ')?retention_analysis:[\\s\\S]*?' + gap + 'detailed_description:)'
    + '[\\s\\S]*?' + gap + 'overall_soundscape:[\\s\\S]*?' + gap + 'non_diegetic_music:');
export const REWRITTEN = sections('\\n\\s*'), REWRITTEN_ON_A_LINE = sections('\\s');
// Where the definitions end, the picture description and the first words said of a subject, as in comfy_library.py.
const DEFINED = /(?:its appearance|its voice|shows the place|shows the object)\.[ \t]*\n\s*/;
const AFTER = /\n\s*\n|\n(?=[a-z_]+:)/;
const VISUAL_FIELD = /(?:^|, |body_swap:)[^\S\n]*(?:integrated_multimodal_description|detailed_description)[^\S\n]*:\s*/m;
const NEXT_FIELD = /^[^\S\n]*[a-z][a-z_]*[^\S\n]*:/m;
const SHOT_MARK = /^\s*(\[[^\]\n]{1,40}\]\s*)+/;
const LOOK = /<Subject (\d+)>(?:\s+is\b|\s*[:=–—-])\s*([^\n,.;:(<]+)/g;

const description = (text, field) => {
    const rest = text.slice(field.index + field[0].length), end = NEXT_FIELD.exec(rest);
    return rest.slice(0, end ? end.index : rest.length).replace(SHOT_MARK, '');
};

function namesBack(sent) {
    const text = sent.trimStart();
    const end = DEFINED.exec(text) ?? AFTER.exec(text);
    const cut = end ? end.index + end[0].length : text.length;
    const names = new Map([...text.slice(0, cut).matchAll(/<Subject (\d+)> is ([^\n]*?)(?: \(also called [^()\n]*\))?[:.](?=\s|$)/g)].map(found => [found[1], found[2]]));
    let body = text.slice(cut);
    if (!body.trim()) return [...names.values()].map(name => '@' + name).join(' ');
    const field = VISUAL_FIELD.exec(body);
    if (field) body = description(body, field);
    return body.replace(/<Subject (\d+)>/g, (all, number) => names.has(number) ? '@' + names.get(number) : all);
}

function pictured(sent) {
    const field = VISUAL_FIELD.exec(sent), looks = new Map();
    for (const [, number, words] of sent.slice(0, field.index).matchAll(LOOK)) if (!looks.has(number)) looks.set(number, words.trim());
    const body = description(sent, field).replace(/<Subject (\d+)>/g, (all, number) => looks.get(number) || all).trimStart();
    return body.slice(0, 1).toUpperCase() + body.slice(1);
}

// asBox (optional): how a list shows a rewrite that kept no sentence, or null for its picture description.
export function shownPrompt(sent, typed, asBox) {
    const named = WRITTEN_OUT.test(sent);
    if (!named && !REWRITTEN.test(sent)) return sent;
    if (typeof typed === 'string' && typed.trim() && (!named || typed.includes('@'))
        && !WRITTEN_OUT.test(typed) && !REWRITTEN.test(typed)) return typed;
    return named ? namesBack(sent) : asBox?.(sent) ?? pictured(sent);
}

// The words typed for the generate node `nodeId` of a workflow sent with a request (the sentence its rewrite was made
// from, while the box still holds that rewrite or the sentence; else the box); undefined when there are none, or the
// text was linked in from another node.
export function typedIn(workflow, nodeId) {
    const nodes = (Array.isArray(workflow?.nodes) ? workflow.nodes : []).filter(node => node?.type === 'FreeVideoGenerate');
    const node = nodes.find(item => String(item.id) === String(nodeId)) ?? (nodes.length === 1 ? nodes[0] : null);
    if (!node || node.inputs?.some(input => input?.name === 'text' && input.link != null)) return undefined;
    const box = node.widgets_values?.[0];
    if (typeof box !== 'string') return undefined;
    const versions = node.properties?.freevideo_prompt_versions;
    return versions?.selected === 'rewritten' && typeof versions.original === 'string' && versions.original.trim()
        && (box === versions.rewritten || box === versions.original) ? versions.original : box;
}

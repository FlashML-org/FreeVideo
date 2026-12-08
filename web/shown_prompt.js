// What a list calls a request that is still waiting. A prompt with "@name" is sent with its definitions written out in
// front of it (cast_mention.js), which are not a name: the box as typed travels in the workflow sent along. The saved
// video is named the same way (freevideo_engine/comfy_library.py typed_prompt).
const WRITTEN_OUT = /^\s*(?:body_swap:\s*)?(?:subject_definitions:|(?:setting|prop): [\s\S]*?<Picture \d+> shows the (?:place|object)\.)/;
// Where the definitions end, as in comfy_library.py.
const DEFINED = /(?:its appearance|its voice|shows the place|shows the object)\.[ \t]*\n\s*/;
const AFTER = /\n\s*\n|\n(?=[a-z_]+:)/;

export function shownPrompt(sent, typed) {
    if (!WRITTEN_OUT.test(sent)) return sent;
    if (typeof typed === 'string' && typed.includes('@') && !WRITTEN_OUT.test(typed)) return typed;
    const text = sent.trimStart();
    const end = DEFINED.exec(text) ?? AFTER.exec(text);
    const cut = end ? end.index + end[0].length : text.length;
    const names = new Map([...text.slice(0, cut).matchAll(/<Subject (\d+)> is ([^\n]*?)[:.](?=\s|$)/g)].map(found => [found[1], found[2]]));
    const body = text.slice(cut);
    if (!body.trim()) return [...names.values()].map(name => '@' + name).join(' ');
    return body.replace(/<Subject (\d+)>/g, (all, number) => names.has(number) ? '@' + names.get(number) : all);
}

// The words in the box of the generate node `nodeId` of a workflow sent with a request; undefined when there are none,
// or the text was linked in from another node.
export function typedIn(workflow, nodeId) {
    const nodes = (Array.isArray(workflow?.nodes) ? workflow.nodes : []).filter(node => node?.type === 'FreeVideoGenerate');
    const node = nodes.find(item => String(item.id) === String(nodeId)) ?? (nodes.length === 1 ? nodes[0] : null);
    if (!node || node.inputs?.some(input => input?.name === 'text' && input.link != null)) return undefined;
    return typeof node.widgets_values?.[0] === 'string' ? node.widgets_values[0] : undefined;
}

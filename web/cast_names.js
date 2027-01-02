// Names as they are compared and found after an @ in a text, for the page's first file too: nothing of the library or of the
// prompt's definitions is in it (cast_mention.js has those, and hands these on).
export const escape = text => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
// Small letters, each letter staying one letter (İ and ß stay as they are).
const one = (letter, to) => { const made = to === 'up' ? letter.toUpperCase() : letter.toLowerCase(); return [...made].length === 1 ? made : letter; };
export const foldName = text => [...text].map(letter => one(letter)).join('');
// A name as a pattern that takes small and capital letters alike.
export const loose = name => [...name].map(letter => {
    const low = letter.toLowerCase(), up = letter.toUpperCase();
    return low !== up && [...low].length === 1 && [...up].length === 1 ? `[${low}${up}]` : escape(letter);
}).join('');

// Map(another name → the handle of the one who goes by it) of the people a prompt can name. One that is somebody's handle, or that
// two go by, names nobody.
export function otherHandles(people) {
    const taken = new Set(people.map(person => foldName(person.handle ?? person.name ?? ''))), found = new Map();
    for (const person of people) for (const name of person.also ?? []) {
        const fold = foldName(name);
        if (taken.has(fold)) continue;
        if (!found.has(fold)) found.set(fold, new Map());
        found.get(fold).set(person.handle ?? person.name, name);
    }
    return new Map([...found.values()].filter(said => said.size === 1).map(said => { const [[handle, name]] = said; return [name, handle]; }));
}

// Where `@name` of these names stands in a text; `also`: otherHandles.
export function namedRanges(text, names, also = new Map()) {
    const exact = new Map([...also, ...names.filter(Boolean).map(name => [name, name])]);
    if (!exact.size || !text.includes('@')) return [];
    const alike = new Map();
    for (const [said, name] of exact) alike.set(foldName(said), (alike.get(foldName(said)) ?? new Set()).add(name));
    // A name written in Latin letters does not end in the middle of a longer word ("@Su Wanda" is not "@Su Wan").
    const whole = name => loose(name) + (/[A-Za-z0-9_]$/.test(name) ? '(?![A-Za-z0-9_])' : '');
    const pattern = new RegExp('@(' + [...exact.keys()].sort((a, b) => b.length - a.length).map(whole).join('|') + ')', 'gu');
    const ranges = [];
    for (const match of text.matchAll(pattern)) {
        const ones = alike.get(foldName(match[1])), name = exact.get(match[1]) ?? (ones.size === 1 ? [...ones][0] : undefined);
        if (name) ranges.push({start: match.index, end: match.index + 1 + match[1].length, name});
    }
    return ranges;
}

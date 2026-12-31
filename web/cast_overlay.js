// Shows @mentions of characters in the accent colour. The textarea keeps the text; while a mention is present a copy of
// the text (same font, wrapping and scroll) is drawn over it and the textarea's own glyphs are made transparent.
import {mentionRanges} from './cast_mention.js';
import {lineLengths} from './lora_triggers.js';

const COPIED = ['fontFamily', 'fontSize', 'fontWeight', 'fontStyle', 'fontVariantLigatures', 'letterSpacing', 'wordSpacing', 'lineHeight',
    'textIndent', 'textTransform', 'tabSize', 'paddingTop', 'paddingRight', 'paddingBottom', 'paddingLeft', 'direction'];

// One prompt per line: a length that counts is drawn in the accent colour (the danger colour when it is out of `range`),
// and a line without one shows the Duration's length after it, faint (s2-bl2 B). Not part of the text.
export function lengthMarks(text, {fallback, range}) {
    const marks = [], ghosts = [];
    const byNumber = new Map(lineLengths(text).lines.map(found => [found.line, found]));
    let offset = 0, number = 0;
    for (const line of text.split('\n')) {
        // Numbered as lineLengths numbers them; a line that is only a length is not among them.
        const found = line.trim() ? byNumber.get(++number) : undefined;
        if (found?.mark) {
            const lead = offset + line.length - line.trimStart().length;
            const over = range && (found.seconds < range.shortest || (range.longest != null && found.seconds > range.longest));
            marks.push({start: lead + found.mark.start, end: lead + found.mark.end, className: over ? 'fv-line-seconds fv-line-over' : 'fv-line-seconds'});
        } else if (found && fallback) ghosts.push({at: offset + line.trimEnd().length, text: fallback});
        offset += line.length + 1;
    }
    return {marks, ghosts};
}

// `people()` lists the characters present in the media list: [{name}]. `lines()` (optional) is null, or
// {fallback: '10s', range: {shortest, longest}} while one prompt per line is on.
export function attachMentionOverlay(input, {people, lines = () => null}) {
    const mirror = document.createElement('div'), inner = document.createElement('div');
    mirror.className = 'fv-mention-mirror'; mirror.setAttribute('aria-hidden', 'true'); mirror.hidden = true;
    mirror.append(inner);
    // The copy is placed from the box's offsets, so its containing block must be the box's own parent: an outer positioned
    // ancestor (the Create column) would not scroll with a scrolled column and the copy would sit that far off the box.
    const host = input.parentNode, hostWasStatic = getComputedStyle(host).position === 'static';
    if (hostWasStatic) host.style.position = 'relative';
    host.insertBefore(mirror, input.nextSibling);
    let composing = false, disposed = false;
    function layout() {
        const style = getComputedStyle(input);
        for (const name of COPIED) mirror.style[name] = style[name];
        Object.assign(mirror.style, {left: `${input.offsetLeft + input.clientLeft}px`, top: `${input.offsetTop + input.clientTop}px`,
            width: `${input.clientWidth}px`, height: `${input.clientHeight}px`, opacity: input.disabled ? '.5' : ''});
        inner.style.transform = `translateY(${-input.scrollTop}px)`;
    }
    function refresh() {
        if (disposed) return;
        const text = input.value, said = composing ? null : lines();
        const {marks, ghosts} = said ? lengthMarks(text, said) : {marks: [], ghosts: []};
        const mentions = composing ? [] : mentionRanges(text, people()).filter(range => !marks.some(mark => range.start < mark.end && range.end > mark.start));
        const ranges = [...mentions.map(range => ({...range, className: 'fv-mention'})), ...marks].sort((a, b) => a.start - b.start);
        const live = ranges.length > 0 || ghosts.length > 0;
        input.classList.toggle('fv-mention-live', live); mirror.hidden = !live;
        if (!live) { inner.replaceChildren(); return; }
        const parts = []; let at = 0;
        const ghostAt = (limit) => { for (const ghost of ghosts) if (ghost.at >= at && ghost.at <= limit && !ghost.done) {
            ghost.done = true;
            if (ghost.at > at) parts.push(document.createTextNode(text.slice(at, ghost.at)));
            const faint = document.createElement('span'); faint.className = 'fv-line-ghost'; faint.dataset.text = `[${ghost.text}]`; parts.push(faint); at = ghost.at; } };
        for (const range of ranges) {
            ghostAt(range.start);
            if (range.start > at) parts.push(document.createTextNode(text.slice(at, range.start)));
            const name = document.createElement('span'); name.className = range.className; name.textContent = text.slice(range.start, range.end);
            parts.push(name); at = range.end;
        }
        ghostAt(text.length);
        parts.push(document.createTextNode(text.slice(at) + (text.endsWith('\n') ? '​' : '')));
        inner.replaceChildren(...parts);
        layout();
    }
    const listeners = [], listen = (target, name, fn) => { target.addEventListener(name, fn); listeners.push(() => target.removeEventListener(name, fn)); };
    listen(input, 'input', refresh);
    listen(input, 'scroll', () => { if (!mirror.hidden) inner.style.transform = `translateY(${-input.scrollTop}px)`; });
    listen(input, 'compositionstart', () => { composing = true; refresh(); });
    listen(input, 'compositionend', () => { composing = false; refresh(); });
    listen(window, 'resize', () => { if (!mirror.hidden) layout(); });
    const observer = typeof ResizeObserver === 'function' ? new ResizeObserver(() => { if (!mirror.hidden) layout(); }) : null;
    observer?.observe(input);
    return {refresh, dispose() { disposed = true; observer?.disconnect(); listeners.forEach(stop => stop()); mirror.remove(); input.classList.remove('fv-mention-live'); if (hostWasStatic) host.style.position = ''; }};
}

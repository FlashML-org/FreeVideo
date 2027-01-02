// Canvas/Pillow use the same wrapping, baseline and backing geometry.
import {fontCSS, fontStack, loadFonts, FONT_KEYS} from './fonts.js';
let tablePromise, tableFailures = 0, known = null;
// Chromium answers a failed import of an address with the same failure for as long as the page is open, so a read after a
// failure asks another one. `again`: where the page has the table (its own build's address differs from this file's).
export function loadCoverage(again = null) {
    return tablePromise ||= (tableFailures && again ? import(/* @vite-ignore */ `${again}?again=${tableFailures}`) : import('./editor_text_coverage.js'))
        .then(module => known = module.default).catch(e => { tablePromise=null; tableFailures++; throw e; });
}
export const loadTextFonts = () => loadFonts(FONT_KEYS.flatMap(k => [[k,400],[k,700]]));
// What the font lacks is drawn by FreeVideo's other faces, as the export does it; what none has shows the box, as export refuses it.
export const textFontStack = name => fontStack(name, {alone: true});
// A letter written as itself and its accent, or a Korean syllable as its parts (as some files have them), as the one character the
// faces have. freevideo_engine/editor_text.py does the same.
const PARTS=/[\u0300-\u036f\u1100-\u11ff\u3099\u309a]/, composed=text=>PARTS.test(text) ? text.normalize('NFC') : text;
const within=(face,c)=>{const ranges=face.ranges,cp=c.codePointAt(0);let lo=0,hi=ranges.length;while(lo<hi){const mid=(lo+hi)>>>1;if(ranges[mid][0]<=cp)lo=mid+1;else hi=mid;}return lo>0&&cp<=ranges[lo-1][1];};
const facesOf=(font,bold,table)=>{const weight=bold ? '700' : '400';return [table[font][weight],table.sans[weight]];};
// What a text is drawn with: where a letter of it is only in a face of another script, the plain sans those faces go with, so that one
// line never mixes two looks. A sign such as the euro takes its own face beside any font. The same as editor_text.py.
export function faceFor(text, font, bold, table=known) {
    const other=table?.other;
    if(!other) return {font,bold};
    const own=facesOf(font,bold,table), has=(faces,c)=>faces.some(face=>within(face,c));
    return Array.from(composed(text)).some(c=>/\p{L}/u.test(c) && !has(own,c) && has(other,c)) ? {font:'sans',bold:false} : {font,bold};
}
export function missingGlyphs(text, font, bold, table) {
    const faces=[...facesOf(font,bold,table),...table.other??[]], contains=c=>faces.some(face=>within(face,c));
    return [...new Set(Array.from(composed(text)))].filter(c => !['\n','\t'].includes(c) && !contains(c));
}
// Written without spaces between the words (Chinese, Japanese, Thai): a line may end at any of these.
const APART=/[\s\u0e00-\u0e7f\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef\u{20000}-\u{3ffff}]/u;
// A line ends between two words; a word longer than a line is cut where the line is full, as every line is without `words`.
// The same as editor_text.py.
export function wrapText(text, measure, width, words=true) {
    const lines=[];
    for (const paragraph of text.replaceAll('\t','    ').split('\n')) {
        let line=[], advance=0;
        for (const char of paragraph) {
            const amount=measure(char); let first=false;      // a space that would start a line
            while (line.length && advance+amount>width) {
                let at=line.length;
                if (words && !APART.test(char)) while (at && !APART.test(line[at-1])) at--;
                if (!at) at=line.length;
                const full=line.slice(0,at).join('');
                lines.push(words ? full.trimEnd() : full); line=line.slice(at); advance=line.reduce((sum,c)=>sum+measure(c),0);
                if (words && !line.length && char===' ') { first=true; break; }
            }
            if (first) continue;
            line.push(char); advance+=amount;
        }
        lines.push(line.join(''));
    }
    return lines;
}
export function textLayout(ctx,text,style,kind,width,height) {
    const size=Math.max(1,Math.round(style.size*height));
    const face=faceFor(text,style.font,!!style.bold);
    ctx.font=fontCSS(face.font, face.bold ? 700 : 400, size, {alone: true});
    ctx.textBaseline='alphabetic'; ctx.textAlign='left'; ctx.fontKerning='none';
    const metric=c=>ctx.measureText(c), measure=c=>metric(c).width;
    let allLines=wrapText(composed(text),measure,width*.86);
    // Two lines of a subtitle are shown: whole words never cost it the words at its end.
    if (kind==='subtitle' && allLines.length>2) { const full=wrapText(composed(text),measure,width*.86,false); if (full.length<=2) allLines=full; }
    const lines=kind==='subtitle' ? allLines.slice(0,2) : allLines;
    const advances=lines.map(line=>Array.from(line).reduce((x,c)=>x+measure(c),0));
    const boxes=lines.map(line=>{
        let x=0,box=null;
        for(const char of line) {
            const m=metric(char), b=[x-m.actualBoundingBoxLeft,-m.actualBoundingBoxAscent,x+m.actualBoundingBoxRight,m.actualBoundingBoxDescent];
            if(b[2]>b[0] && b[3]>b[1]) box=box ? [Math.min(box[0],b[0]),Math.min(box[1],b[1]),Math.max(box[2],b[2]),Math.max(box[3],b[3])] : b;
            x+=m.width;
        }
        return box || [0,-size*.8,0,0];
    });
    const top=Math.min(...boxes.map((b,i)=>b[1]+i*size*1.2)), bottom=Math.max(...boxes.map((b,i)=>b[3]+i*size*1.2));
    const stroke=style.backing==='outline' ? Math.max(1,Math.round(size*.06)) : 0;
    const w=Math.max(...advances,0), h=bottom-top+stroke*2, x=width*(style.x??.5)-w/2;
    const y=kind==='subtitle' ? style.position==='top' ? height*style.margin : height*(1-style.margin)-h : height*style.y-h/2;
    const align=style.align||'center';
    return {lines,size,stroke,overTwo:allLines.length>2,bounds:[x-stroke,y,w+2*stroke,h],positions:advances.map((a,i)=>[x+(w-a)*(align==='left'?0:align==='right'?1:.5),y+stroke-top+i*size*1.2])};
}
export function drawText(ctx,entry,width,height) {
    const style=entry.style, layout=textLayout(ctx,entry.text,style,entry.text_kind,width,height);
    ctx.save(); ctx.globalAlpha=entry.opacity??1;
    const [x,y,w,h]=layout.bounds,size=layout.size;
    if(style.backing==='box') {
        ctx.fillStyle='rgba(0,0,0,.6)'; ctx.beginPath(); ctx.roundRect(x-size*.5,y-size*.15,w+size,h+size*.3,size*.15); ctx.fill();
    }
    ctx.lineWidth=layout.stroke*2; ctx.lineJoin='round';
    for(let i=0;i<layout.lines.length;i++) {
        let [x,y]=layout.positions[i];
        for(const char of layout.lines[i]) {
            if(layout.stroke) { ctx.strokeStyle='rgba(0,0,0,.85)'; ctx.strokeText(char,x,y); }
            ctx.fillStyle=style.color; ctx.fillText(char,x,y); x+=ctx.measureText(char).width;
        }
    }
    ctx.restore(); return layout;
}
export const overTwoHint=t=>t('Over two lines','超过两行');
export const missingHint=(chars,t)=>chars.length ? t('This font is missing {chars}. Choose another font.','这款字体缺少：{chars}，请换一种字体。', { chars: chars.join(' ') }) : '';

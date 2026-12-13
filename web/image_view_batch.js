// The picture page's "Generation mode" group: Single or Batch, and for a batch how many pictures. It sits between "Frame & size"
// and "Advanced" and keeps its choice in this browser. What a batch does (sending, stopping, counting) is image_batch.js; the page
// (image_view.js) reads this group's choice when Generate is pressed.
import { fieldNote } from './field_note.js';
import { BATCH_DEFAULT, BATCH_MIN, clampCount } from './image_batch.js';
import { button, el, readStore, section, t, tip, writeStore } from './image_view_ui.js';

const KEY = 'freevideo.imageView.batch';

export function imageViewBatch({onChange = () => {}} = {}) {
    const saved = readStore(KEY, {});
    let mode = saved.mode === 'batch' ? 'batch' : 'single', busy = false;
    const group = section('mode', {title: t('Generation mode', '生成方式'), iconName: 'sliders'});
    const seg = el('div', 'fv-iv-seg'); seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', t('Generation mode', '生成方式'));
    const single = button('', {label: t('Single', '单次'), name: t('Single', '单次')});
    const batch = button('', {label: t('Batch', '批量'), name: t('Batch', '批量')});
    single.dataset.mode = 'single'; batch.dataset.mode = 'batch';
    seg.append(single, batch);
    const count = el('input'); count.type = 'number'; count.min = String(BATCH_MIN); count.step = '1'; count.required = true;
    count.value = String(clampCount(saved.count));
    count.setAttribute('aria-label', t('Number of images', '生成数量'));
    tip(count, t('Number of images', '生成数量'), t('Adds the images to the queue, each with a new seed', '把这些图片依次加入队列，每张使用新的种子'));
    const field = el('label', 'fv-iv-field fv-iv-field-wide'); field.append(el('span', 'fv-iv-field-key', t('Number of images', '生成数量')), count);
    const note = fieldNote(count, {t, place: () => field});
    group.body.append(seg, field);

    const keep = () => writeStore(KEY, {mode, count: clampCount(count.value)});
    function paint() {
        single.setAttribute('aria-pressed', String(mode === 'single')); batch.setAttribute('aria-pressed', String(mode === 'batch'));
        for (const b of [single, batch]) { b.disabled = busy; }
        // One picture asks for no count: the field is not there, rather than greyed.
        field.hidden = mode !== 'batch'; count.disabled = busy;
        group.meta.textContent = mode === 'batch' ? t('Batch', '批量') : '';
    }
    for (const [name, b] of [['single', single], ['batch', batch]]) b.addEventListener('click', () => { if (busy || mode === name) return; mode = name; keep(); paint(); onChange(); });
    count.addEventListener('input', () => onChange());
    // A count that is not a whole number of at least two comes back to one the page can use; the line under the field says so.
    count.addEventListener('change', () => { if (count.value !== '') note.settle(); count.value = String(clampCount(count.value)); keep(); onChange(); });
    paint();
    return {
        element: group.element, group,
        mode: () => mode,
        batch: () => mode === 'batch',
        // The count to make, a whole number of at least two (an empty or odd box is read as the default).
        count: () => clampCount(count.value),
        // While a batch goes on its choice cannot be changed.
        lock(value) { if (busy === value) return; busy = value; paint(); },
        paint,
    };
}

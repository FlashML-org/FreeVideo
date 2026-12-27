import { setTip } from './tip_words.js';
import { cutTip } from './cut_tip.js';
import './has_mirror.js';
import { createErrorPanel, errorText, createErrorReport, adviceFor } from './error_panel.js';
import { installNativeErrorGuard } from './native_errors.js';
import { installTranslateGuard } from './translate_guard.js';
import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";
// Through the sign-in proxy every change ComfyUI's page and FreeVideo make proves this device (web/proxy_proof.js; it
// also installs itself when ComfyUI loads it, this is in case it loads later).
import('./proxy_proof.js').then(({installProof}) => installProof(api)).catch(() => {});
import { openEditorView } from './editor_loader.js';
import { beginWorkspaceRestore, finishWorkspaceRestore, waitForLauncherRestore } from './workspace_restore.js';
import { skinSelect } from './fv_select.js';
import { openStudio, loraPanel, loraWarning } from "./studio.js";
import { createGenerationProgress, referenceTrimText, thermalText, powerLimitText, sharedGpuText, keepSoundText, encoderFileText, encoderFilePath } from './generation_progress.js';
import { createProgressConnection } from './progress_connection.js';
import { notifyCompatibility } from './compatibility.js';
import { clearWorkflowDrafts, workflowPersist } from './workflow_drafts.js';
import { installMirror } from './user_store_mirror.js';
import { startUpdateChecks, productVersion } from './updates.js';
import { startWhatsNew } from './whatsnew.js';
import { startWhiteboxWorker } from './whitebox_worker.js';
import { startDoneNotify, askDesktopPermission, DESKTOP_SETTING } from './done_notify.js';
import { installNavigation, refreshNavigation, preferredView, collapseWorkspaces, openImage } from './view_navigation.js';
import { videoModelState } from './video_model.js';
import { isLaunchVisit, freeVideoInFront } from './launch_visit.js';
import { openFreeVideoWorkflow } from './launcher.js';
import { agentInterfaceState } from './agent_connect.js';
import { attachReferencePicker, referenceItems, syncReferencePrompt, referenceInputs, mediaRows, mediaNodeOf, withoutReferenceGaps, requestRow } from './prompt_references.js';
import { expandCast } from './cast_mention.js';
import { pinSoon } from './private_pin.js';
import { openReferenceMenu } from './image_library.js';
import { requestText } from './prompt_sections.js';
import { timedText } from './timed_prompt.js';
import { outputDownloadURL, checkedDownload, anchoredNotice, unreadableVideoText } from './output_download.js';
import { shareButton } from './share.js';
import { reportFileName } from './report_issue.js';
import { rememberPromptDraft, savePromptDraft, trackPromptDraft, watchPromptHistory, promptHistoryRestoring } from './prompt_draft.js';
import { cleanOptionalWidgets, cleanOptionalPrompt, optionalInputValue, cleanAudioUse } from './optional_inputs.js';
import { regenerateResult, createSecondPassQueue, enableNode, upscaleWork } from './studio_queue.js';
import { secondPassAction } from './result_actions.js';
import { openImageEditor, icon } from './image_editor.js';
import { imageGenerationSupported } from './image_generation.js';
import { createCastLibrary } from './cast_library.js';
import { mediaName, uploadMedia } from './media_upload.js';
import { MAX_LISTED, mediaFull } from './model_limits.js';
import { MAX_MIDDLE, secondsOf, defaultTime, timeProblems, timeRange, problemText, middleNotice, middleInfo, labels as middleLabels, shown as shownTime } from './middle_frames.js';
import { swapState, requestRows, swapMissing, withPrefix, peopleOf } from './replace_state.js';
import { swapMissingText } from './replace_person.js';
import { issueButton } from './issue_button.js';
import { attach as attachPlayer } from './glass/player_bar.js';
import { enlarged, toggleEnlarge } from './video_enlarge.js';
import { userMessage } from './user_message.js';
import { AUDIO_USE, usesOriginal, checkOriginal, checkedLength, failureText, multipleText, createUseSwitch, originalBlocked, stuckText, liftBlock } from './audio_original.js';
import { isChinese, translator, keepShortWordsUnder, LANGUAGE, pageLanguage } from './i18n.js';
// What the page keeps only in this browser is also kept in the engine's user data (user_store_mirror.js); the
// page reads and writes this browser's copy as before.
try { installMirror({app}); } catch { /* the page works as it did */ }

const cn = isChinese();
const text = translator(cn);
const style = document.createElement("style");
style.textContent = `
.fv-panel{box-sizing:border-box;width:100%;height:100%;padding:16px;background:var(--fv-card);color:var(--fv-ink);border:1px solid var(--fv-border);border-radius:var(--fv-r-md,12px);font:13px/1.6 var(--fv-font);overflow:auto;color-scheme:dark}
.fv-panel *{box-sizing:border-box}.fv-toolbar,.fv-row,.fv-links{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.fv-panel .fv-links{justify-content:center}.fv-panel[data-freevideo=result]>.fv-note{text-align:center;text-wrap:balance}
.fv-panel .fv-toolbar{padding:4px 0 8px}.fv-panel .fv-stats{text-align:center}.fv-panel .fv-stat{padding:10px 3px;border-radius:var(--fv-r-md,12px);background:var(--fv-raised)}
.fv-panel .fv-stats[hidden]{display:none}
.fv-panel .fv-connected{display:flex;align-items:center;justify-content:center;gap:6px;flex-wrap:wrap;margin:10px 0}.fv-panel .fv-connection{border:1px solid var(--fv-border);border-radius:var(--fv-r-sm,8px);padding:5px 9px;background:var(--fv-selected);color:var(--fv-accent);font-size:var(--fv-micro,12px)}
.fv-panel :focus-visible{outline:2px solid var(--fv-accent);outline-offset:2px}
.fv-panel[data-freevideo=result]{display:flex;flex-direction:column;justify-content:center}.fv-panel[data-freevideo=result][data-hx-ppr]{justify-content:flex-start}.fv-panel .fv-connected-card{text-align:center;padding:28px 12px;border:1px solid var(--fv-border);border-radius:var(--fv-r-md,12px);color:var(--fv-muted);background:var(--fv-raised)}
.fv-panel button,.fv-panel select,.fv-panel a{box-sizing:border-box;min-height:var(--fv-h-sm,32px);border:1px solid var(--fv-border);border-radius:var(--fv-r-sm,8px);background:var(--fv-raised);color:var(--fv-ink);padding:5px 10px;font:inherit;font-weight:var(--fv-medium,500);cursor:pointer;text-decoration:none}
.fv-panel button:hover,.fv-panel a:hover{background:var(--fv-hover)}.fv-panel button:disabled{opacity:.45;cursor:wait}
.fv-panel select{max-width:170px}.fv-panel .fv-toolbar>.fv-select{width:auto}.fv-note[hidden]{display:none}.fv-note{color:var(--fv-muted);font-size:var(--fv-micro,12px);margin:8px 0;white-space:pre-wrap}.fv-error{color:var(--fv-danger)}.fv-panel .fv-depth-only input,.fv-panel .fv-lines-only input,.fv-panel .fv-sound input{min-height:0;height:16px}.fv-panel .fv-depth-only,.fv-panel .fv-lines-only{display:flex;align-items:center;gap:6px;margin:0 0 8px;white-space:nowrap;font-size:var(--fv-micro);cursor:pointer}
.fv-mode{font-size:var(--fv-micro,12px);color:var(--fv-accent)}
.fv-panel .fv-time{display:flex;align-items:center;gap:8px;margin:8px 0 0}.fv-panel .fv-time input{width:92px;min-height:var(--fv-h-sm,32px);padding:4px 8px;border:1px solid var(--fv-border);border-radius:var(--fv-r-sm,8px);background:var(--fv-bg);color:var(--fv-ink);font:inherit;font-size:16px}.fv-panel .fv-time input[aria-invalid=true]{border-color:var(--fv-danger)}.fv-panel .fv-time-error{margin:4px 0 0;color:var(--fv-danger);font-size:var(--fv-micro,12px)}
.fv-card{border:1px solid var(--fv-border);border-radius:var(--fv-r-md,12px);padding:10px;margin-top:10px;background:var(--fv-raised)}
.fv-card[data-enabled=false]{opacity:.5}.fv-file{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;min-width:60px}
.fv-preview{display:block;width:100%;max-height:160px;object-fit:contain;margin:8px 0;border-radius:var(--fv-r-sm,8px);background:var(--fv-bg)}
.fv-card audio{width:100%;height:36px;margin:8px 0}.fv-empty{padding:35px 12px;text-align:center;color:var(--fv-muted);border:1px dashed var(--fv-border);border-radius:var(--fv-r-md,12px);margin-top:12px}
.fv-stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:6px;margin-bottom:9px}.fv-stat strong{display:block;color:var(--fv-ink);font-size:var(--fv-strong,16px);font-weight:var(--fv-semibold,600);font-variant-numeric:tabular-nums}.fv-stat span{font-size:var(--fv-micro,12px);color:var(--fv-muted)}
/* The node panels on the canvas (not the copies inside views): one control radius, 32 px controls, padding on the grid. */
.fv-panel:not(:is(dialog,.fv-studio) .fv-panel) :is(button,select,a,.fv-select-trigger,.fv-cast-add,.fv-cast-avatar,input[type=number],input[type=text]){border-radius:var(--fv-rad-ctl,12px)}
.fv-panel:not(:is(dialog,.fv-studio) .fv-panel) :is(button,a,.fv-select-trigger):not(.fv-cast-add,.fv-cast-avatar,[role=switch]){display:inline-flex;align-items:center;justify-content:center;gap:var(--fv-sp-8,8px);height:var(--fv-ctl,32px);min-height:var(--fv-ctl,32px);padding:0 var(--fv-sp-12,12px);line-height:16px}
.fv-panel:not(:is(dialog,.fv-studio) .fv-panel) :is(.fv-card,.fv-empty,.fv-connected-card,.fv-stat,.fv-preview){border-radius:var(--fv-rad-ctl,12px)}
.fv-panel:not(:is(dialog,.fv-studio) .fv-panel) select,.fv-panel:not(:is(dialog,.fv-studio) .fv-panel) .fv-select>select{height:var(--fv-ctl,32px);min-height:var(--fv-ctl,32px);padding:0 calc(var(--fv-sp-32,32px) + var(--fv-sp-4,4px)) 0 var(--fv-sp-12,12px)!important;line-height:normal}
/* On a phone-width window the node panels' controls are finger targets too (44 px), like every view's (a11y.css). */
@media(max-width:720px){.fv-panel:not(:is(dialog,.fv-studio) .fv-panel) :is(button,a,.fv-select-trigger):not(.fv-cast-add,.fv-cast-avatar,[role=switch]),.fv-panel:not(:is(dialog,.fv-studio) .fv-panel) select,.fv-panel:not(:is(dialog,.fv-studio) .fv-panel) .fv-select>select{height:var(--fv-touch,44px);min-height:var(--fv-touch,44px)}}
/* The result panel is a column that centres its children: the report button needs no auto side margins for that. */
.fv-panel[data-freevideo=result]>.fv-report-download{margin-left:0;margin-right:0}
`;
document.head.append(style);

// The node view in the page's language: socket names, and the values of lists, in words; switches show no words (their
// knob says on or off). Display only: the saved values stay what the engine reads. Set again after a workflow loads,
// since a saved workflow carries the names of the language it was saved in. In English it keeps ComfyUI's own names.
const SLOT_WORDS = {first: ['First frame', '首帧'], 'First frame': ['First frame', '首帧'], last: ['Last frame', '尾帧'], 'Last frame': ['Last frame', '尾帧'],
    references: ['Reference images', '参考图'], loras: ['LoRA', 'LoRA'], LoRAs: ['LoRA', 'LoRA'], conditioning: ['Conditioning', '条件输入'], media: ['Media', '素材'],
    text: ['Prompt', '提示词'], reference_audio: ['Reference audio', '参考音频'], 'Reference audio': ['Reference audio', '参考音频'], video: ['Video', '视频'],
    report: ['Report', '报告'], 'Report JSON': ['Report', '报告']};
const VALUE_WORDS = {
    control_after_generate: {fixed: ['Keep fixed', '保持固定'], increment: ['Increment', '递增'], decrement: ['Decrement', '递减'], randomize: ['New each run', '每次随机']},
    step_cache: {none: ['Off', '关'], 'easycache-av': ['Audio and video cache', '音画缓存'], fbcache: ['First-block cache', '首块缓存']},
    audio_use: {reference: ['Reference', '参考'], original: ['Use as is', '原样使用']},
};
const LABEL_WORDS = {audio_use: ['Audio use', '音频用途']};
// Node titles in the page's language, shown on the canvas and in search only: the saved title stays as it is, and a
// title the user typed is shown as typed.
const TITLE_WORDS = {'FreeVideo · Generate & Preview': ['FreeVideo · Generate & Preview', 'FreeVideo · 生成与预览'], 'FreeVideo · Video + Audio': ['FreeVideo · Video + Audio', 'FreeVideo · 视频 + 音频'],
    'FreeVideo · Media': ['FreeVideo · Media', 'FreeVideo · 素材'], 'FreeVideo · LoRA': ['FreeVideo · LoRA', 'FreeVideo · LoRA'], 'FreeVideo · LoRAs': ['FreeVideo · LoRA', 'FreeVideo · LoRA'],
    'FreeVideo · First / Last Frame': ['FreeVideo · First / Last Frame', 'FreeVideo · 首尾帧'], 'FreeVideo · Reference (experimental)': ['FreeVideo · Reference (experimental)', 'FreeVideo · 参考（实验）']};
// The generate node's inputs: the English is the name and tip the node itself has (freevideo_engine/comfy_nodes.py).
const INPUT_WORDS = [
    ['width', ['Width', '宽度']],
    ['height', ['Height', '高度']],
    ['seconds', ['Duration (s)', '时长（秒）']],
    ['seed', ['Seed', '种子']],
    ['force_regenerate', ['Force regeneration', '重新生成'], ['Generate again even when an identical completed video is saved locally.', '跳过已保存结果的缓存。']],
    ['preview', ['Preview first', '先出预览'], ['Part of the faster second pass: pause after the half-resolution first pass and save it as a preview. Run the second pass from the result when it looks right; it continues from the same latents.', '先出低分辨率预览，满意后在结果里点“继续二采”，成片与直接生成一致。']],
    ['refine_from', ['Second pass of preview', '继续二采'], ["Set by the Run second pass button: the preview video to continue. The second pass uses the preview's own prompt, seed, size and inputs.", '从这个预览继续生成全分辨率视频。']],
    ['continue_from', ['Extend from video', '接着生成']],
    ['frames', ['Total frames', '帧数']],
    ['first_frame_reference', ['First-frame reference', '首帧参考'], ['Reduces drift.', '减小漂移']],
    ['voice_reference', ['Voice reference', '声音参考'], ['Keeps the opening voice consistent in extended dialogue.', '接着生成对白时，沿用原视频开头的声音，让前后声音一致。']],
    ['hide_tail', ['Hide dialogue tail', '隐藏对白尾段'], ['Generates and discards 17 extra frames to keep dialogue moving between parts.', '多生成 17 帧后丢弃，让对白在前后两段之间连贯。']],
    ['step_cache', ['Step cache', '步间缓存'], ['Reuses work between similar sampling steps to finish sooner, with a small change to the result.', '复用相近采样步之间的计算，更快完成，结果会有细微变化。']],
    ['upscale_factor', ['Upscale factor', '放大倍数'], ['Second pass only: a smaller factor starts from a larger first pass, for more detail and a longer run.', '二采时成片相对一采的放大倍数。']],
    ['allow_empty_prompt', ['Allow empty prompt', '允许空提示词'], ['Generates from an empty prompt instead of asking for one.', '提示词为空时直接生成，不再提示。']],
];
const ENGLISH = LANGUAGE === 'en' && !cn;
function localizeNode(node) {
    if (ENGLISH) return;
    for (const slot of [...(node.inputs || []), ...(node.outputs || [])]) {
        // A widget's socket (shown while a link is dragged) reads like its widget.
        const name = (SLOT_WORDS[slot.name] && text(...SLOT_WORDS[slot.name])) || (slot.widget?.name && node.widgets?.find(widget => widget.name === slot.widget.name)?.label);
        if (name) slot.localized_name = name;
    }
    for (const widget of node.widgets || []) {
        const names = VALUE_WORDS[widget.name];
        if (names) { widget.options ||= {}; widget.options.getOptionLabel = value => names[value] ? text(...names[value]) : value; }
        if (widget.type === 'toggle') { widget.options ||= {}; widget.options.on = widget.options.off = ' '; }
        if (LABEL_WORDS[widget.name]) widget.label = text(...LABEL_WORDS[widget.name]);
        // The empty prompt box says what goes in it (ComfyUI puts the input's name there).
        if (widget.name === 'text' && widget.inputEl) widget.inputEl.placeholder = text('Describe the scene', '描述画面');
    }
    node.setDirtyCanvas?.(true, true);
}

function el(tag, label, className) {
    const element = document.createElement(tag);
    if (label !== undefined) element.textContent = label;
    if (className) element.className = className;
    return element;
}
function button(label, title, action) {
    const b = el("button", label); b.type = "button"; b.title = title; b.onclick = action; return b;
}
function viewURL(file, type = "input") {
    const split = file.lastIndexOf("/");
    return api.apiURL("/view?" + new URLSearchParams({
        filename: file.slice(split + 1), subfolder: split < 0 ? "" : file.slice(0, split), type,
    }));
}
const MEDIA_EXTENSIONS = {
    image: ["png", "jpg", "jpeg", "webp", "bmp", "tif", "tiff"],
    video: ["mp4", "mov", "webm", "mkv", "m4v"],
    audio: ["wav", "mp3", "flac", "ogg", "m4a", "aac", "opus"],
};
const extensionOf = name => name.includes(".") ? name.split(".").pop().toLowerCase() : "";
const acceptList = kinds => kinds.flatMap(kind => MEDIA_EXTENSIONS[kind]).map(ext => "." + ext).join(",");
function mediaKindOrNull(name) {
    const ext = extensionOf(name);
    return Object.keys(MEDIA_EXTENSIONS).find(kind => MEDIA_EXTENSIONS[kind].includes(ext)) ?? null;
}
function mediaKind(name) {
    const kind = mediaKindOrNull(name);
    if (!kind) throw new Error(text("Choose an image, video or audio file", "请选择图片、视频或音频文件"));
    return kind;
}
function skippedNote(names) {
    const found = [...new Set(names.map(extensionOf).filter(Boolean).map(ext => "." + ext))], kinds = found.slice(0, 3);
    const more = found.length > 3, n = names.length;
    const list = kinds.join(text(', ', '、')), types = more ? text('{types} and more', '{types} 等', { types: list }) : list;
    if (!kinds.length) return n === 1 ? text('Skipped 1 unsupported file', '已跳过 1 个不支持的文件') : text('Skipped {count} unsupported files', '已跳过 {count} 个不支持的文件', { count: n });
    return n === 1 ? text('Skipped 1 unsupported file ({types})', '已跳过 1 个不支持的文件（{types}）', { types })
        : text('Skipped {count} unsupported files ({types})', '已跳过 {count} 个不支持的文件（{types}）', { count: n, types });
}

const referenceHelp = () => text('Each reference image counts as one media item.', '每张参考图片各占一个素材名额。');
const referenceLabel = index => text('Reference image {number}', '参考图片 {number}', { number: index + 1 });
// Socket names follow the interface language, like the panel's chips (localizeNode).
const referenceSocket = referenceLabel;

function syncReferenceSockets(node) {
    if (!node.inputs || !node.addInput) return;
    const last = referenceInputs.reduce((at, name, index) => node.inputs.find(i => i.name === name)?.link != null ? index : at, -1);
    const count = Math.min(8, last + 2);
    for (let index = node.inputs.length - 1; index >= 0; index--) {
        const position = referenceInputs.indexOf(node.inputs[index].name);
        if (position >= count && node.inputs[index].link == null) node.removeInput(index);
    }
    for (let index = 0; index < count; index++) {
        const name = referenceInputs[index];
        if (!node.inputs.some(i => i.name === name)) node.addInput(name, 'IMAGE', {shape: node.inputs.find(i => i.name === 'reference')?.shape});
        const input = node.inputs.find(i => i.name === name);
        input.label = referenceSocket(index); input.tooltip = referenceHelp();
    }
    const images = referenceInputs.map(name => node.inputs.find(i => i.name === name)).filter(Boolean);
    const others = node.inputs.filter(i => !referenceInputs.includes(i.name));
    const audio = others.findIndex(i => i.name === 'reference_audio');
    const at = audio < 0 ? others.length : audio;
    node.inputs.splice(0, node.inputs.length, ...others.slice(0, at), ...images, ...others.slice(at));
    node.inputs.forEach((input, index) => {
        const link = node.graph?.links?.get?.(input.link) ?? node.graph?.links?.[input.link];
        if (link) link.target_slot = index;
    });
    node.setDirtyCanvas?.(true, true);
}

function mediaPanel(node, mount = null) {
    const serialized = node.widgets.find(w => w.name === "assets");
    serialized.type = "hidden";
    serialized.computeSize = () => [0, -4];
    serialized.draw = () => {};
    const panel = el("div", undefined, "fv-panel"); panel.dataset.freevideo = "media";
    panel.freevideoMediaNode = node; // A copy of this panel elsewhere (the media tray) leads back to its node.
    panel.tabIndex = 0;
    const toolbar = el("div", undefined, "fv-toolbar");
    const note = el("div", "", "fv-note"); note.setAttribute("role", "status");
    // Russian and Ukrainian: a short word in the panel's messages stays with the next word, whatever writes them.
    keepShortWordsUnder(note);
    const cards = el("div"), connections = el("div", undefined, "fv-connected");
    const picker = el("input"); picker.type = "file"; picker.multiple = true;
    picker.accept = acceptList(["image", "video", "audio"]); picker.hidden = true;
    const add = button(text("Add", "添加"), text("Add images, video or audio", "添加图片、视频或音频"), () => {
        if (libraryMenu?.box.isConnected) { libraryMenu.close(); return; }
        libraryMenu = openReferenceMenu({api, viewURL, anchor: add, host: panel, onComputer: () => picker.click(),
            onPick: (file, id, source) => fromLibrary(file, id, source ? {source} : undefined),
            state: () => ({used: picked, full: !!mediaFull(read())})});
    });
    let libraryMenu = null; const picked = new Set();
    // A saved picture is already an input file (options.source): the row names it, so no second copy is made.
    const fromLibrary = (file, id, options) => (options?.source ? addInput(options.source, options) : upload([file], options))
        .then(() => { picked.add(id); libraryMenu?.refresh(); });
    async function addInput(file, {role: as} = {}) {
        const rows = read();
        if (mediaFull(rows)) { message(fullText(rows), true); return; }
        const use = ['reference', 'first', 'last'].includes(as) ? as : role.value;
        rows.push({file, role: mediaKind(file) === "image" ? use : "reference", enabled: true}); update(rows);
    }
    const generateImage = button(text('Generate with AI', 'AI 生成'), text('Generate with AI', 'AI 生成'), () => newImage());
    generateImage.classList.add('fv-media-generate'); generateImage.hidden = !imageGenerationSupported();
    const audioPicker = el('input'); audioPicker.type = 'file'; audioPicker.multiple = true;
    audioPicker.accept = acceptList(["audio"]); audioPicker.hidden = true;
    const addAudio = button(text('Reference audio', '参考音频'),
        text('Add a voice, music or rhythm reference (its first 15 seconds at most are used)', '添加音色、音乐或节奏参考（最多使用前 15 秒）'), () => audioPicker.click());
    const role = el("select"); role.setAttribute("aria-label", text("Use new images as", "新图片用途"));
    for (const [value, label] of [["reference", text("Reference", "参考")], ["first", text("First frame", "首帧")], ["last", text("Last frame", "尾帧")]]) {
        const option = el("option", label); option.value = value; role.append(option);
    }
    role.value = 'reference';
    toolbar.append(add, generateImage, addAudio, skinSelect(role), picker, audioPicker); panel.append(toolbar, note, connections, cards);
    const cast = createCastLibrary({api, text, viewURL, uploadOne});
    const places = createCastLibrary({api, text, viewURL, uploadOne, kind: 'setting'});
    const props = createCastLibrary({api, text, viewURL, uploadOne, kind: 'prop'});
    const libraries = el('div', undefined, 'fv-cast-libraries'); libraries.append(cast.element, places.element, props.element, cast.notice);
    panel.prepend(libraries);
    const read = () => {
        const rows = JSON.parse(serialized.value || "[]");
        if (!Array.isArray(rows) || rows.length > MAX_LISTED) throw new Error(listFullText());
        return rows;
    };
    const listFullText = () => text('The media list is full (256 items, including disabled ones). Remove some to add more.', '素材已满 256 个（含未启用的），请先移除不用的素材。');
    const fullText = rows => mediaFull(rows) === 'list' ? listFullText() : text("Use at most 32 media items", "最多使用 32 个素材");
    const message = (value, error = false) => { note.textContent = value; note.hidden = !value; note.classList.toggle("fv-error", error); };
    const update = rows => { serialized.value = JSON.stringify(rows); node.graph?.change(); pinSoon(); window.dispatchEvent(new CustomEvent('freevideo-media', {detail: node.id})); };
    const changed = event => { if (String(event.detail) === String(node.id)) render(); };
    window.addEventListener('freevideo-media', changed);
    // The video this panel feeds: its canvas is the natural shape for a keyframe crop.
    const graphLink = id => node.graph?.links?.get?.(id) ?? node.graph?.links?.[id];
    const videoSize = () => {
        for (const other of node.graph?._nodes || node.graph?.nodes || []) {
            const input = other.inputs?.find(i => i.name === 'media' && i.link != null);
            if (!input || String(graphLink(input.link)?.origin_id) !== String(node.id)) continue;
            const size = name => Number(other.widgets?.find(w => w.name === name)?.value);
            if (size('width') > 0 && size('height') > 0) return {width: size('width'), height: size('height')};
        }
        return null;
    };
    // The length of the video this panel feeds, for the range of the middle frames; null when it is not connected.
    const videoSeconds = () => {
        for (const other of node.graph?._nodes || node.graph?.nodes || []) {
            const input = other.inputs?.find(i => i.name === 'media' && i.link != null);
            if (!input || String(graphLink(input.link)?.origin_id) !== String(node.id)) continue;
            const value = Number(other.widgets?.find(w => w.name === 'seconds')?.value);
            if (value > 0) return value;
        }
        return null;
    };
    // One file into ComfyUI's input folder, through FreeVideo's streaming upload.
    async function uploadOne(file, onProgress = null) {
        return uploadMedia(api, file, {onProgress});
    }
    // The share of the file sent so far, once at least one percent has gone.
    const percent = fraction => fraction >= 0.01 ? ` · ${Math.floor(fraction * 100)}%` : '';
    // An agent's edit leaves its editor document beside the picture: open that, so people continue its layers.
    async function agentEdit(file) {
        if (!file.startsWith('freevideo/agent/') || mediaKind(file) !== 'image') return null;
        try {
            const response = await fetch(viewURL(file.replace(/\.[^./]+$/, '.edit.json')), {cache: 'no-store'});
            if (!response.ok) return null;
            const doc = await response.json(), base = doc?.version === 2 && doc.layers?.find(l => l.id === 'base');
            return base?.src ? {edit: doc, source: base.src} : null;
        } catch { return null; }
    }
    async function editImage(file, tool = null) {
        if (node.isUploading) return;
        const original = read().find(row => row.file === file);
        if (!original) return;
        const agent = original.edit ? null : await agentEdit(original.file);
        const source = original.source || agent?.source || original.file;
        // Other pictures in this panel can be placed on the image as layers.
        const library = read().filter(row => row.file !== file && mediaKind(row.file) === 'image')
            .map(row => ({file: row.file, label: mediaName(row)}));
        let outcome;
        try {
            outcome = await openImageEditor({source, name: source, target: videoSize(), edit: original.edit || agent?.edit || null, role: original.role,
                t: text, resolve: viewURL, upload: uploadOne, library, tool});
        } catch (error) { message(text('This image could not be opened for editing. Choose another image.', '这张图片无法打开编辑。请重新选择一张。'), true); return; }
        if (!outcome) return;
        // The cards may have changed meanwhile; find this one again by its file.
        const rows = read(), at = rows.findIndex(row => row.file === file);
        if (at < 0) return;
        if (outcome.restore) {
            const {source: kept, edit: _, ...rest} = rows[at];
            rows[at] = {...rest, file: kept || rest.file}; update(rows);
            message(text('Restored the original image.', '已恢复原图。')); return;
        }
        node.isUploading = true; add.disabled = true; addAudio.disabled = true;
        message(text('Uploading the edited image…', '正在上传编辑后的图片…'));
        try {
            const result = await uploadOne(new File([outcome.blob], outcome.name, {type: outcome.blob.type}),
                fraction => message(text('Uploading the edited image', '正在上传编辑后的图片') + percent(fraction)));
            const latest = read(), index = latest.findIndex(row => row.file === file);
            if (index < 0) return;
            const hasOriginal = outcome.edit.layers.some(layer => layer.id === 'base');
            latest[index] = {...latest[index], file: result.file, ...(hasOriginal ? {source} : {}), edit: outcome.edit}; update(latest);
            message(hasOriginal ? text('The edited image is saved, and the original is kept.',
                '编辑后的图片已保存，原图已保留。') : '');
        } catch (error) { message(userMessage(error, text, text('Could not save the image. Try again.', '未能保存图片，请重试。')), true); }
        finally { node.isUploading = false; add.disabled = false; addAudio.disabled = false; }
    }
    async function newImage() {
        if (node.isUploading) return;
        if (mediaFull(read())) { message(fullText(read()), true); return; }
        const library = read().filter(row => mediaKind(row.file) === 'image')
            .map(row => ({file: row.file, label: mediaName(row)}));
        let outcome;
        try {
            outcome = await openImageEditor({target: videoSize(), role: role.value, t: text,
                resolve: viewURL, upload: uploadOne, library});
        } catch { message(text('This image could not be opened for editing. Choose another image.', '这张图片无法打开编辑。请重新选择一张。'), true); return; }
        if (!outcome?.blob) return;
        if (mediaFull(read())) { message(fullText(read()), true); return; }
        node.isUploading = true; add.disabled = addAudio.disabled = generateImage.disabled = true;
        message(text('Saving the image…', '正在保存图片…'));
        try {
            const result = await uploadOne(new File([outcome.blob], outcome.name, {type: outcome.blob.type}),
                fraction => message(text('Saving the image', '正在保存图片') + percent(fraction)));
            message('');
            const latest = read();
            latest.push({file: result.file, name: outcome.name, role: role.value, enabled: true, edit: outcome.edit});
            update(latest);
        } catch (error) { message(userMessage(error, text, text('Could not save the image. Try again.', '未能保存图片，请重试。')), true); }
        finally { node.isUploading = false; add.disabled = addAudio.disabled = generateImage.disabled = false; }
    }
    function restoreImage(file) {
        const rows = read(), at = rows.findIndex(row => row.file === file);
        if (at < 0 || !rows[at].source) return;
        const {source, edit: _, ...rest} = rows[at];
        rows[at] = {...rest, file: source}; update(rows);
        message(text('Restored the original image. Edit it again to reapply the changes.', '已恢复原图；再次编辑可以重新应用修改。'));
    }
    // The one-line note under an audio card's Reference | Use as is switch: what a click changed, or why it cannot.
    let useNote = null;
    const paintUseNote = box => { box.textContent = useNote.value; box.classList.toggle('fv-error', useNote.error); box.hidden = false; };
    const clearUseNote = () => { useNote = null; for (const box of cards.querySelectorAll('.fv-audio-use-note')) box.hidden = true; };
    window.addEventListener('freevideo-audio-blocked', clearUseNote);
    // The sound the node's own "Audio use" is about with nothing connected: the only one in the panel. The engine uses the same rule.
    const nodeAudioUse = () => node.widgets?.find(w => w.name === 'audio_use');
    const byNode = rows => {
        const sounds = rows.filter(row => row.enabled !== false && mediaKind(row.file) === 'audio');
        return nodeAudioUse()?.value === AUDIO_USE.original && node.inputs?.find(i => i.name === 'reference_audio')?.link == null
            && sounds.length === 1 && !usesOriginal(sounds[0]) ? sounds[0] : null;
    };
    // Reference | Use as is: the choice is checked against the file before it is kept.
    function useSwitch(row) {
        const say = (value, error = false) => {
            useNote = {file: row.file, value, error};
            const box = [...cards.querySelectorAll('.fv-audio-use-note')].find(b => b.dataset.file === row.file); // the card may have been drawn again since the click
            if (box) { paintUseNote(box); box.scrollIntoView({block: 'nearest'}); }
        };
        const group = createUseSwitch({t: text, use: usesOriginal(row) || byNode(read())?.file === row.file && row.enabled !== false ? AUDIO_USE.original : AUDIO_USE.reference, onPick: async value => {
            const current = read(), at = current.findIndex(r => r.file === row.file);
            if (at < 0) return;
            clearUseNote();
            if (value === AUDIO_USE.reference) { if (byNode(current)?.file === row.file) nodeAudioUse().value = AUDIO_USE.reference; const {use: _use, range: _range, ...rest} = current[at]; current[at] = rest; update(current); return; }
            if (current.some((other, i) => i !== at && other.enabled !== false && usesOriginal(other))) { message(multipleText(text), true); return; }
            // A continued video cannot be lifted from here: say why. A preview is turned off once the clip passes its check.
            if (stuckText(text)) { say(stuckText(text), true); return; }
            const lifting = originalBlocked();
            group.set(AUDIO_USE.original, true);
            const result = await checkOriginal(api, {...current[at], use: AUDIO_USE.original});
            const latest = read(), now = latest.findIndex(r => r.file === row.file);
            if (now < 0) return;
            if (!result.ok) { group.set(AUDIO_USE.reference); message(failureText(result, text), true); return; }
            let note = '';
            if (lifting) {
                const lifted = liftBlock(text);
                if (!lifted.ok) { group.set(AUDIO_USE.reference); say(lifted.text, true); return; }
                note = lifted.note;
            } else if (originalBlocked()) { group.set(AUDIO_USE.reference); return; } // a preview or a continued video turned on while the clip was checked: it stays a reference
            latest[now] = {...latest[now], use: AUDIO_USE.original}; update(latest);
            if (note) say(note);
        }});
        return group;
    }
    // The time of a middle frame, in seconds; a finding about it stands under the field.
    function timeRow(row, index, rows) {
        const seconds = videoSeconds(), range = timeRange(seconds);
        const mine = rows.filter(other => other.enabled !== false && other.role === 'middle');
        const found = timeProblems(mine.map(secondsOf), seconds).find(item => mine[item.index] === rows[index]);
        const line = el('div', undefined, 'fv-time');
        const input = el('input'); input.type = 'number'; input.step = '0.1'; input.min = '0'; input.inputMode = 'decimal';
        if (range) input.max = shownTime(range.max);
        input.value = Number.isFinite(secondsOf(row)) ? String(secondsOf(row)) : '';
        const id = `fv-time-${node.id}-${index}`;
        input.id = id; input.setAttribute('aria-label', `${middleLabels.time(text)} (${middleLabels.unit(text)})`);
        if (found) { input.setAttribute('aria-invalid', 'true'); input.setAttribute('aria-describedby', id + '-error'); }
        input.onchange = () => { const latest = read(); latest[index] = {...latest[index], seconds: input.value === '' ? NaN : Number(input.value)}; update(latest); };
        const label = el('label', middleLabels.time(text)); label.htmlFor = id;
        line.append(label, input, el('span', middleLabels.unit(text)));
        if (!found) return [line];
        const error = el('div', problemText(found, seconds, text), 'fv-time-error'); error.id = id + '-error'; error.setAttribute('role', 'alert');
        return [line, error];
    }
    function render() {
        for (const preview of cards.querySelectorAll("video,audio")) {
            preview.pause(); preview.removeAttribute("src"); preview.load();
        }
        cards.replaceChildren();
        let rows;
        try { rows = read(); } catch (error) {
            const unreadable = text('The media list cannot be read. Add the media again.', '素材列表无法读取，请重新添加素材。');
            message(error?.name === 'SyntaxError' ? unreadable : userMessage(error, text, unreadable), true); return;
        }
        const active = rows.filter(row => row.enabled !== false);
        const linked = name => node.inputs?.find(i => i.name === name)?.link != null;
        // A Generate node that continues a video takes these keyframes as pictures, so they may sit beside references.
        const continuing = (node.outputs?.[0]?.links || []).some(id => {
            const target = node.graph?.getNodeById(node.graph?.links[id]?.target_id);
            return target?.type === 'FreeVideoGenerate' && (target.freevideoContinues?.()
                || optionalInputValue('continue_from', target.widgets?.find(w => w.name === 'continue_from')?.value) !== '');
        });
        const first = active.filter(row => row.role === "first").length + Number(linked('first'));
        const last = active.filter(row => row.role === "last").length + Number(linked('last'));
        const middle = active.filter(row => row.role === 'middle');
        const refs = active.filter(row => row.role === "reference").length + referenceInputs.filter(linked).length + Number(linked('reference_audio'));
        connections.replaceChildren();
        for (const [name, label] of [['first', text('First frame', '首帧')], ['last', text('Last frame', '尾帧')], ...referenceInputs.map((name, index) => [name, referenceLabel(index)]), ['reference_audio', text('Reference audio', '参考音频')]]) {
            if (!linked(name)) continue;
            const link = node.graph?.links[node.inputs.find(i => i.name === name).link];
            const source = link && node.graph?.getNodeById(link.origin_id);
            const chip = el('span', `${label} · ${text('Connected', '已连接')}`, 'fv-connection');
            setTip(chip, {name: source?.title || source?.type || label}); connections.append(chip);
        }
        const middleProblem = middleNotice(active, {first, last, references: refs, seconds: videoSeconds()}, text);
        const audioUnlinked = node.widgets?.find(w => w.name === 'audio_use')?.value === 'original' && !linked('reference_audio') && !active.some(usesOriginal) && !byNode(active);
        // With several, "use as is" is chosen on one of the cards.
        const audioHint = !audioUnlinked ? '' : active.some(row => mediaKind(row.file) === 'audio')
            ? text('Choose "Use as is" on the audio card, or set "Audio use" to "reference", before generating.', '请在音频卡片上选“原样使用”，或把“音频用途”改为“参考”后再生成。')
            : text('Connect audio to "Reference audio", or set "Audio use" to "reference", before generating.', '请连接“参考音频”，或把“音频用途”改为“参考”后再生成。');
        message(audioHint ? audioHint : refs > 32 ? text('There are more than 32 references; remove some before generating.', '参考素材超过 32 个，可移除部分后再生成。') : (first || last || middle.length) && continuing ? (middle.length ? middleLabels.continuing(text) : text("When extending a video, the first and last frames are used as references.", "接着生成时，首尾帧会用作参考图。")) : first > 1 || last > 1 ? text("Keep only one first frame and one last frame enabled.", "首帧和尾帧各只能启用一张图片。") : middleProblem ? middleProblem : middleInfo(active, videoSeconds(), text) ? middleInfo(active, videoSeconds(), text) : "", Boolean(audioUnlinked || refs > 32 || first > 1 || last > 1 || middleProblem && !continuing));
        if (!rows.length && !connections.childElementCount) cards.append(el("div", text("Drop images or video here", "拖入图片或视频"), "fv-empty"));
        if (!rows.length && connections.childElementCount) cards.append(el('div', text('Media comes from the connected inputs; no upload is needed.', '素材来自已连接的输入，无需上传。'), 'fv-connected-card'));
        rows.forEach((row, index) => {
            const card = el("div", undefined, "fv-card"); card.dataset.enabled = String(row.enabled !== false);
            const top = el("div", undefined, "fv-row");
            const enabled = el("input"); enabled.type = "checkbox"; enabled.checked = row.enabled !== false;
            enabled.setAttribute("aria-label", text("Use media", "使用素材")); enabled.onchange = () => {
                if (enabled.checked && usesOriginal(rows[index]) && rows.some((other, i) => i !== index && other.enabled !== false && usesOriginal(other))) {
                    enabled.checked = false; message(multipleText(text), true); return;
                }
                if (enabled.checked && mediaFull(rows) === 'used') { enabled.checked = false; message(fullText(rows), true); return; }
                rows[index].enabled = enabled.checked; update(rows);
            };
            const label = el("span", mediaName(row), "fv-file"); cutTip(label, mediaName(row));
            const select = el("select"); select.setAttribute("aria-label", text("Media role", "素材用途"));
            // One width for every role, whatever the options say in the current state: "Middle frame" is the longest usual one.
            select.style.width = cn ? '7.5em' : '10em';
            const kind = mediaKind(row.file);
            const full = active.filter(other => other.role === 'middle').length >= MAX_MIDDLE && row.role !== 'middle';
            for (const [value, title] of (kind === "image" ? [["reference", text("Reference", "参考")], ["first", text("First frame", "首帧")],
                    ["middle", full ? middleLabels.roleFull(text) : middleLabels.role(text)], ["last", text("Last frame", "尾帧")]] : [["reference", text("Reference", "参考")]])) {
                const option = el("option", title); option.value = value; if (value === 'middle' && full) option.disabled = true; select.append(option);
            }
            select.value = row.role;
            select.onchange = () => {
                const was = rows[index].role;
                rows[index].role = select.value;
                if (select.value === 'middle' && was !== 'middle') {
                    rows[index].seconds = defaultTime(rows.filter((other, i) => i !== index && other.enabled !== false && other.role === 'middle').map(secondsOf), videoSeconds());
                } else if (select.value !== 'middle') delete rows[index].seconds;
                update(rows);
            };
            top.append(enabled, label);
            if (row.source) top.append(el('span', text('Edited', '已编辑'), 'fv-edited'));
            if (kind === "audio") top.append(useSwitch(row)); else top.append(select);
            card.append(top);
            if (row.role === 'middle' && kind === 'image') card.append(...timeRow(row, index, rows));
            if (kind === "audio") {
                const useBox = el('div', '', 'fv-audio-use-note'); useBox.setAttribute('role', 'status'); useBox.dataset.file = row.file; useBox.hidden = true;
                if (useNote?.file === row.file) paintUseNote(useBox);
                card.append(useBox);
            }
            const preview = el(kind === "image" ? "img" : kind); preview.className = "fv-preview";
            preview.src = viewURL(row.file);
            if (kind === "image") {
                preview.loading = "lazy"; preview.alt = label.textContent;
                // The picture itself opens the editor; a badge says so on hover.
                const wrap = el("div", undefined, "fv-preview-wrap");
                const badge = el("button", undefined, "fv-preview-edit"); badge.type = "button";
                badge.innerHTML = icon("edit", 14); badge.append(el("span", text("Edit", "编辑")));
                badge.title = text("Crop, retouch, add text or layers", "裁剪、修图、加文字或图层");
                badge.onclick = event => { event.stopPropagation(); editImage(row.file); };
                preview.title = text("Edit image", "编辑图片"); preview.onclick = () => editImage(row.file);
                wrap.append(preview, badge); card.append(wrap);
                const size = videoSize();
                if (size && (row.role === "first" || row.role === "middle" || row.role === "last")) {
                    // A keyframe of another shape is centre-cropped when the video starts; offer the crop now.
                    preview.addEventListener("load", () => {
                        const off = Math.abs(Math.log((preview.naturalWidth / preview.naturalHeight) / (size.width / size.height))) > .02;
                        if (!off || !preview.isConnected) return;
                        const note = el("div", undefined, "fv-shape-note");
                        note.append(el("span", text('Different aspect ratio from the video; it will be center-cropped.',
                            '和视频比例不同，会居中裁剪。')),
                            button(text("Adjust crop", "调整裁剪"), text("Choose what the video keeps", "选择视频保留的画面"), () => editImage(row.file, "crop")));
                        wrap.after(note);
                    }, {once: true});
                }
            } else {
                preview.preload = "metadata"; if (kind === "video") { preview.muted = true; preview.playsInline = true; }
                card.append(preview);
                attachPlayer(preview, card, {t: text, click: true, volume: true, speed: true,
                    full: kind === "video" ? {shown: () => enlarged(preview), toggle: key => toggleEnlarge(preview, {t: text, opener: key})} : null});
            }
            let showLength = () => {};
            if (kind === "video" && row.role === "reference") {
                // Off by default: the video itself is the reference. Depth only: its depth picture is; composition only: a
                // line drawing of it is, which carries its layout but not its motion (compared side by side). Either way its
                // picture and colours are not asked for, and at most one is on.
                const only = (key, other, words, title) => {
                    const label = el("label", undefined, `fv-${key}-only`), box = el("input");
                    box.type = "checkbox"; box.checked = row[key] === true;
                    box.onchange = () => { if (box.checked) { rows[index][key] = true; delete rows[index][other]; } else delete rows[index][key]; update(rows); };
                    label.append(box, el("span", words)); setTip(label, {name: words, use: title});
                    return label;
                };
                card.append(only("depth", "lines", text("Depth only (white model)", "仅参考深度（白模）"), text("Uses a colorless white model of this video to guide the new video's camera and positions. Describe the motion in the prompt.", "转成没有颜色的白模后作参考，用来引导新视频的镜头和位置。动作请写进提示词。")),
                    only("lines", "depth", text("Composition only", "仅参考构图"), text("Uses a line drawing of this video, so the new video follows its layout, not its motion or colors.", "转成线稿后作参考：新视频沿用它的构图，不沿用动作和颜色。")));
            }
            if (kind === "video") {
                const sound = el("label", undefined, "fv-sound"); const box = el("input"); box.type = "checkbox"; box.checked = row.sound !== false;
                box.onchange = () => { if (box.checked) delete rows[index].sound; else rows[index].sound = false; showLength(); update(rows); };
                sound.append(box, el("span", text("Use the video's sound", "使用视频声音"))); card.append(sound);
            }
            if (kind !== "image") {
                // References are cut to the generated length (at most 15 s); say so before the run.
                // A video used without its sound has no audio to cut; audio used as is is not cut.
                const length = el("div", "", "fv-note"); length.hidden = true; card.append(length);
                showLength = () => {
                    const long = preview.duration > 15.05 && Number.isFinite(preview.duration);
                    length.hidden = !long || row.sound === false || rows[index]?.sound === false || usesOriginal(row);
                    if (long) length.textContent = row.start > 0
                        ? text('Audio length: {seconds} s; uses up to 15 s from {start} s, within the video length.',
                            '音频长 {seconds} 秒，从第 {start} 秒起最多取 15 秒且不超过视频时长。', { seconds: preview.duration.toFixed(1), start: row.start })
                        : text('Audio length: {seconds} s; uses up to the first 15 s within the video length.',
                            '音频长 {seconds} 秒，最多取前 15 秒且不超过视频时长。', { seconds: preview.duration.toFixed(1) });
                };
                preview.onloadedmetadata = () => showLength();
            }
            const controls = el("div", undefined, "fv-row");
            const move = delta => { const target = index + delta; if (target < 0 || target >= rows.length) return; [rows[index], rows[target]] = [rows[target], rows[index]]; update(rows); };
            if (kind === "image") {
                controls.append(button(text("Edit", "编辑"), text("Crop, retouch, add text or layers", "裁剪、修图、加文字或图层"), () => editImage(row.file)));
                if (row.source) controls.append(button(text("Original", "恢复原图"), text("Use the original image again; the edit can be reopened", "改回原图；之后仍可重新编辑"), () => restoreImage(row.file)));
            }
            controls.append(button("↑", text("Move earlier", "向前移动"), () => move(-1)), button("↓", text("Move later", "向后移动"), () => move(1)),
                button(text("Remove", "移除"), text("Remove from this request; keep the uploaded file", "从本次请求移除，保留已上传文件"), () => { rows.splice(index, 1); update(rows); }));
            card.append(controls); cards.append(card);
        });
        // A saved choice is checked again; a clip the server now refuses goes back to Reference.
        const saved = rows.find(row => row.enabled !== false && usesOriginal(row));
        if (saved && !checkedLength(saved)) checkOriginal(api, saved).then(result => {
            if (result.ok || result.code === 'unreachable') return;
            const latest = read(), at = latest.findIndex(row => row.file === saved.file && usesOriginal(row));
            if (at < 0) return;
            const {use: _use, range: _range, ...rest} = latest[at]; latest[at] = rest; update(latest);
            message(failureText(result, text), true);
        });
    }
    let uploading = false;
    // What stops a run with middle frames before it is queued (the same findings as the notice line).
    function middleBlock() {
        let rows;
        try { rows = read().filter(row => row.enabled !== false); } catch { return ''; }
        if (!rows.some(row => row.role === 'middle')) return '';
        const linked = name => node.inputs?.find(i => i.name === name)?.link != null;
        const continues = (node.outputs?.[0]?.links || []).some(id => {
            const target = node.graph?.getNodeById(node.graph?.links[id]?.target_id);
            return target?.type === 'FreeVideoGenerate' && (target.freevideoContinues?.()
                || optionalInputValue('continue_from', target.widgets?.find(w => w.name === 'continue_from')?.value) !== '');
        });
        if (continues) return '';
        const count = role => rows.filter(row => row.role === role).length;
        const references = count('reference') + referenceInputs.filter(linked).length + Number(linked('reference_audio'));
        return middleNotice(rows, {first: count('first') + Number(linked('first')), last: count('last') + Number(linked('last')), references, seconds: videoSeconds()}, text);
    }
    serialized.serializeValue = () => {
        if (node.isUploading) throw new Error(text("Wait for media uploads to finish before running", "请等待素材上传完成后再生成"));
        // Replace person: the two slots are the media, and both are needed.
        if (swapState(node)) {
            const missing = swapMissing(swapState(node));
            if (missing) throw new Error(swapMissingText(missing, text));
            return JSON.stringify(requestRows(swapState(node)));
        }
        // The run takes only what it uses (and which character a picture belongs to); the editing data of a picture stays in the workflow.
        const blocked = middleBlock();
        if (blocked) throw new Error(blocked);
        try { return JSON.stringify(read().map(requestRow)); } catch { return serialized.value; }
    };
    // `as` (reference / first / last) places these images without changing the toolbar's choice.
    async function upload(files, {role: as} = {}) {
        if (node.isUploading || !files.length) return;
        const use = ['reference', 'first', 'last'].includes(as) ? as : role.value;
        const chosen = Array.from(files);
        const usable = chosen.filter(file => mediaKindOrNull(file.name));
        const skipped = chosen.filter(file => !mediaKindOrNull(file.name)).map(file => file.name);
        uploading = true; node.isUploading = true; add.disabled = true; addAudio.disabled = true;
        try {
            for (const [index, file] of usable.entries()) {
                if (mediaFull(read())) throw new Error(fullText(read()));
                const kind = mediaKind(file.name);
                const heading = `${text("Uploading", "正在上传")} ${index + 1}/${usable.length} · ${file.name}`;
                message(heading);
                const result = await uploadOne(file, fraction => message(heading + percent(fraction)));
                // Read again after the wait: another place may have changed the list meanwhile.
                const rows = read(); if (mediaFull(rows)) throw new Error(fullText(rows));
                rows.push({file: result.file, ...(result.name || file.name ? {name: result.name || file.name} : {}), role: kind === "image" ? use : "reference", enabled: true}); update(rows);
            }
            if (skipped.length) message(skippedNote(skipped), !usable.length);
        } catch (error) { message(userMessage(error, text, text('Could not upload. Try again.', '未能上传，请重试。')), true); }
        finally { uploading = false; node.isUploading = false; add.disabled = false; addAudio.disabled = false; picker.value = ""; audioPicker.value = ''; }
    }
    picker.onchange = () => upload(picker.files);
    audioPicker.onchange = () => upload(audioPicker.files);
    panel.ondragover = event => { event.preventDefault(); event.stopPropagation(); };
    panel.ondrop = event => { event.preventDefault(); event.stopPropagation(); upload(event.dataTransfer.files); };
    panel.onpaste = event => { if (event.clipboardData?.files.length) { event.preventDefault(); event.stopPropagation(); upload(event.clipboardData.files); } };
    const dispose = () => { window.removeEventListener('freevideo-media', changed); window.removeEventListener('freevideo-audio-blocked', clearUseNote); cast.destroy(); places.destroy(); props.destroy(); };
    if (mount) { mount.append(panel); render(); return dispose; }
    node.freevideoCreateMediaEditor = target => mediaPanel(node, target);
    // The same list, uploads and saved pictures for other surfaces (the media tray); nothing here is a second copy.
    const media = node.freevideoMedia = {
        limit: 32, rows: read, update, upload, addFromLibrary: fromLibrary, busy: () => Boolean(node.isUploading),
        // The newest saved pictures (the Add menu's) and finished videos (the library's), newest first. `file` is what
        // is added (a video is its MP4 in the output folder, so it is uploaded again like any file), `thumb` fits an <img>.
        recent: async ({limit = 8} = {}) => {
            // Loaded when asked (both modules are already in the page): the entry's static imports stay as they were.
            const pictures = import('./image_library.js').then(({imageCards}) => imageCards(api)).then(cards => cards.filter(card => card.thumbnail?.file).slice(0, limit).map(card => {
                const url = viewURL(card.thumbnail.file);
                // The square shows the engine's small copy of a picture of the history; any other picture as itself.
                const thumb = /^freevideo-image\/(?:image-\d{8}-\d{6}-\d{2}\.(?:png|jpg)|[0-9a-f]{32}\.png)$/.test(card.thumbnail.file)
                    ? api.apiURL('/freevideo/library/picture-thumbnail?' + new URLSearchParams({file: card.thumbnail.file})) : url;
                return {id: card.id, name: card.name, kind: 'image', file: card.thumbnail.file, url, thumb, at: Date.parse(card.updated_at) || 0};
            })).catch(() => []);
            // The library's pages hold 1–48 creations (a larger page is refused).
            const videos = import('./library.js').then(async ({libraryPage, videoThumbnailURL}) => ((await libraryPage(text, {limit: Math.min(48, Math.max(1, limit))})).items || [])
                .filter(row => row.kind !== 'image' && typeof row.video === 'string' && row.video)
                // Named as in the library, never by a date or a time: its label, else what it is.
                .map(row => ({id: row.id, name: row.agent?.label || text('Video', '视频'), kind: 'video', file: row.video, url: viewURL(row.video, 'output'), thumb: videoThumbnailURL(row), at: Date.parse(row.created_at) || 0}))).catch(() => []);
            return [...await pictures, ...await videos].sort((a, b) => b.at - a.at).slice(0, limit).map(({at, ...item}) => item);
        },
    };
    node.addDOMWidget("freevideo_media", "freevideo_media", panel, {serialize: false, getMinHeight: () => 300, getMaxHeight: () => 520});
    const removed = node.onRemoved;
    node.onRemoved = function (...args) { dispose(); if (node.freevideoMedia === media) delete node.freevideoMedia; return removed?.apply(this, args); };
    const configure = node.onConfigure;
    node.onConfigure = function (...args) { const result = configure?.apply(this, args); cleanAudioUse(node); queueMicrotask(() => { syncReferenceSockets(node); render(); }); return result; };
    const connectionChanged = node.onConnectionsChange;
    node.onConnectionsChange = function (...args) { const result = connectionChanged?.apply(this, args); queueMicrotask(() => { syncReferenceSockets(node); update(read()); }); return result; };
    const audioUse = node.widgets?.find(w => w.name === 'audio_use');
    if (audioUse) { const chosen = audioUse.callback; audioUse.callback = function (...args) { const result = chosen?.apply(this, args); update(read()); return result; }; }
    syncReferenceSockets(node); node.setSize([460, 460]); render();
}

function resultPanel(node) {
    const input = node.widgets?.find(w => w.name === 'text')?.inputEl;
    if (input?.tagName === 'TEXTAREA') {
        const picker = attachReferencePicker(input, {items: () => referenceItems(node), t: text, view: viewURL});
        const changed = e => {
            if (String(e.detail) !== String(node.id)) return;
            const value = node.widgets.find(w => w.name === 'text').value;
            if (input.value !== value) input.value = value;
            picker.refresh();
        };
        window.addEventListener('freevideo-reference-prompt', changed);
        const removed = node.onRemoved;
        node.onRemoved = function (...args) { picker.dispose(); window.removeEventListener('freevideo-reference-prompt', changed); return removed?.apply(this, args); };
    }
    const panel = el("div", undefined, "fv-panel"); panel.dataset.freevideo = "result";
    // Russian and Ukrainian: a short word in the result's notes stays with the next word, also when they are written again.
    keepShortWordsUnder(panel);
    // Grow the node for the panel's new height. A node that is already tall
    // enough keeps its size, so lay its widgets out again; otherwise the result
    // panel keeps its earlier height and clips the progress area.
    const fitPanel = () => {
        node.setSize([node.size[0], Math.max(node.size[1], node.computeSize()[1])]);
        node.arrange?.(); node.setDirtyCanvas?.(true, true);
    };
    const progress = createGenerationProgress(text, undefined, {api, onLayout: fitPanel});
    panel.append(progress.element, progress.stall, progress.report);
    let showingResult = false;
    node.freevideoReportProgress = message => {
        node.freevideoReportId = progress.updateReport(message);
    };
    node.freevideoShowProgress = message => {
        if (showingResult) {
            panel.replaceChildren(progress.element, progress.stall, progress.report);
            panel.title = ''; node.freevideoPrewarm = '';
            showingResult = false; warn();
        }
        node.freevideoReportProgress(message);
        const fresh = message.reset || message.new_request || message.overall?.reset;
        const retry = message.retry || (fresh ? undefined : node.freevideoProgress?.retry);
        node.freevideoProgress = {...message, retry, received_at: message.received_at ?? Date.now()}; progress.update(node.freevideoProgress);
        if (panel.firstElementChild !== progress.element) panel.prepend(progress.element);
        if (progress.report.parentNode !== panel) panel.append(progress.stall, progress.report);
        fitPanel();
    };
    node.freevideoStopProgress = () => { node.freevideoProgress = null; progress.hide(); };
    const removed = node.onRemoved;
    node.onRemoved = function (...args) { progress.dispose(); return removed?.apply(this, args); };
    const failure = createErrorPanel(text);
    node.freevideoShowFailure = detail => {
        const context = {stage: 'execution', node, graph: app.graph, progress: node.freevideoProgress};
        node.freevideoStopProgress();
        node.freevideoFailureReport = failure.show(detail, true, context);
        node.freevideoFailure = errorText(node.freevideoFailureReport);
        panel.append(failure.element); fitPanel();
    };
    node.freevideoClearFailure = () => { node.freevideoFailure = ''; node.freevideoFailureReport = null; failure.clear(); };
    const warning = el('div', '', 'fv-note');
    const hasLoRA = () => node.inputs?.some(input => input.name === 'loras' && input.link != null);
    const warn = () => {
        warning.hidden = !hasLoRA(); warning.textContent = hasLoRA() ? loraWarning() : '';
        if (panel.lastElementChild !== warning) panel.append(warning);
    };
    panel.append(el("div", text("Video, audio and timings appear here after generation.", "生成后在这里查看视频、音频和耗时。"), "fv-note"));
    const panelMargin = 10;
    const panelHeight = () => {
        // A hidden canvas (the creation panel is open) has no layout to measure; estimate 40 px per notice.
        if (showingResult && !panel.getClientRects().length) {
            const notes = [...panel.children].filter(child => child !== warning && !child.hidden && /\bfv-note\b/.test(child.className)).length;
            return (hasLoRA() ? 240 : 140) + 40 * notes + (progress.stallShown() ? Math.max(90, (progress.stall.scrollHeight || 0) + 18) : 0);
        }
        if (showingResult) {
            const style = getComputedStyle(panel);
            // ComfyUI insets the DOM element by the widget margin on both sides.
            let height = 2 * panelMargin + (parseFloat(style.borderTopWidth) || 0) + (parseFloat(style.borderBottomWidth) || 0)
                + (parseFloat(style.paddingTop) || 0) + (parseFloat(style.paddingBottom) || 0);
            for (const child of panel.children) {
                const style = getComputedStyle(child);
                if (style.display === 'none') continue;
                height += child.offsetHeight + (parseFloat(style.marginTop) || 0) + (parseFloat(style.marginBottom) || 0);
            }
            return height;
        }
        // The 218-character English notice is 8 characters shorter than before.
        // Reserve at least 90px; a narrow node or larger font may wrap further.
        return (hasLoRA() ? 240 : 140) + (node.freevideoFailure ? 280 : 0) + (node.freevideoProgress ? (progress.percentShown?.() === false ? 142 : 190) + 40 * progress.noticeCount() : 0)
            + (progress.stallShown() ? Math.max(90, (progress.stall.scrollHeight || 0) + 18) : 0);
    };
    node.addDOMWidget("freevideo_result", "freevideo_result", panel, {serialize: false, margin: panelMargin, getMinHeight: panelHeight, getMaxHeight: panelHeight});
    const connected = node.onConnectionsChange, configured = node.onConfigure;
    node.onConnectionsChange = function (...args) { const result = connected?.apply(this, args); warn(); queueMicrotask(syncPrompts); return result; };
    // Nodes made from now on carry the 8 + 3 default; a later choice of 8 + 2 is kept.
    node.properties ??= {};
    node.properties.freevideo_refine_v3 = true;
    node.onConfigure = function (...args) {
        const result = configured?.apply(this, args);
        // The earlier private test put a force checkbox at this position,
        // before the public version added sampling-step widgets.
        const base = this.widgets?.find(w => w.name === 'base_steps');
        if (base && typeof base.value === 'boolean') base.value = 8;
        cleanOptionalWidgets(this);
        // Workflows saved with the earlier 8 + 2 default move to the 8 + 3 default once.
        if (!args[0]?.properties?.freevideo_refine_v3) {
            const refine = this.widgets?.find(w => w.name === 'refine_steps');
            const pass = this.widgets?.find(w => w.name === 'two_pass');
            if (refine?.value === 2 && base?.value === 8 && pass?.value !== false) refine.value = 3;
        }
        warn(); return result;
    };
    warn();
    node.freevideoShowPrewarm = function (value) {
        let note = panel.querySelector('.fv-prewarm');
        if (!note) { note = el('div', '', 'fv-note fv-prewarm'); panel.append(note); }
        const onGPU = Number.isFinite(value.gpu_bytes_after);
        const size = onGPU ? ` · ${(value.gpu_bytes_after / 2 ** 30).toFixed(1)} GB` : '';
        const percent = ` · ${Math.min(100, Math.floor(100 * value.done_bytes / value.bytes))}%`;
        note.textContent = value.purpose === 'upscale'
            ? (value.state === 'reading' ? text('Preparing model files', '正在准备模型文件') + percent
                : value.state === 'ready' ? text('Model files ready', '模型文件已就绪') : '')
            : value.state === 'loading' ? text('Preparing the prompt model', '正在准备提示词模型') + size
            : value.state === 'partial' ? text('Prompt model still preparing', '提示词模型仍在准备') + size
            : value.state === 'reading' ? text('Preparing the prompt model', '正在准备提示词模型') + percent
            : value.state === 'ready' ? (onGPU ? text('Prompt model ready', '提示词模型已就绪') + size
                : text('Prompt model ready', '提示词模型已就绪')) : '';
        node.freevideoPrewarm = note.textContent;
        window.dispatchEvent(new CustomEvent('freevideo-prewarm', {detail: {node: node.id, label: note.textContent}}));
    };
    node.freevideoShowResult = function (message) {
        const value = message?.freevideo_summary?.[0]; if (!value) return;
        showingResult = true;
        node.freevideoStopProgress();
        node.freevideoClearFailure();
        node.freevideoLastResult = value;
        window.dispatchEvent(new CustomEvent('freevideo-result', {detail: {node: node.id, value}}));
        panel.replaceChildren(); const resultNotes = [], stats = el("div", undefined, "fv-stats");
        stats.hidden = !!value.result_cache_hit;
        const number = (value, scale, unit) => Number.isFinite(value) && value >= 0 ? `${(value / scale).toFixed(1)} ${unit}` : "—";
        const unified = value.memory_model === 'unified';
        for (const [label, shown] of [[text("Generation", "生成用时"), number(value.sample_seconds, 1, "s")], [text("Total time", "总用时"), number(value.request_seconds, 1, "s")], [unified ? text("Unified memory", "统一内存总量") : text("Peak VRAM", "最高显存"), number(unified ? value.unified_total_bytes : value.vram_peak_bytes, 2 ** 30, "GB")], [unified ? text("Process peak RAM", "进程最高内存") : text("Peak RAM", "最高内存"), number(value.ram_peak_bytes, 2 ** 30, "GB")]]) {
            const stat = el("div", undefined, "fv-stat"); stat.append(el("strong", shown), el("span", label)); stats.append(stat);
        }
        const links = el("div", undefined, "fv-links");
        for (const [label, file] of [[text("Download video", "下载视频"), value.video], [text("Report", "报告"), value.report]]) {
            if (!file) continue;
            const link = el("a", label); link.href = outputDownloadURL(api, file); link.download = file === value.video ? '' : reportFileName();
            link.dataset.fvTip = file === value.video ? 'studio.download' : 'studio.report';
            // Named when clicked, like the creation panel's report: saving it again is not "video.debug (1).json".
            if (file !== value.video) link.onclick = () => { link.download = reportFileName(); };
            else checkedDownload(api, link, file, {missing: () => anchoredNotice(link, unreadableVideoText(text), {below: true})});
            links.append(link);
        }
        links.append(shareButton(value, text));
        links.append(el("span", value.result_cache_hit ? text("Reused previous result", "已复用上次结果") : value.conditioning_cache_hit ? text("Previous inputs reused", "已使用上次的输入") : text("Inputs ready", "输入已准备好"), "fv-mode"));
        if (value.preview) {
            links.append(secondPassAction(text, async () => {
                try { await node.freevideoUpscaleResult(value); }
                catch (error) { node.freevideoShowFailure(error); throw error; }
            }));
        }
        if (value.result_cache_hit) {
            const again = el('button', text('Regenerate', '重新生成')); again.type = 'button';
            again.onclick = async () => {
                again.disabled = true;
                try { await node.freevideoRegenerateResult(value); again.textContent = text('Queued', '已加入队列'); }
                catch (error) { again.disabled = false; node.freevideoShowFailure(error); }
            };
            links.append(again);
        }
        panel.append(stats, links, progress.stall, progress.report);
        for (const row of value.reference_trims || []) panel.append(el("div", referenceTrimText(row, text), "fv-note fv-trim-note"));
        if (value.low_memory && !value.result_cache_hit) resultNotes.push(el("div", text('Generation was slow; try a lower resolution or shorter video.', '生成较慢，可降低分辨率或缩短时长后再试。'), "fv-note"));
        if (value.virtual_memory && !value.result_cache_hit) resultNotes.push(el("div", text('Generation was slower because Windows was low on virtual memory. Search the Start menu for “Advanced system settings”, open Performance › Settings › Advanced › Virtual memory › Change, choose “System managed size”, then restart the computer.', '这次生成因 Windows 虚拟内存不足而变慢。可在开始菜单搜索“高级系统设置”，依次打开“性能”的“设置”、“高级”、“虚拟内存”的“更改”，选“系统管理的大小”，然后重启电脑。'), "fv-note"));
        if (value.thermal && !value.result_cache_hit) resultNotes.push(el("div", thermalText(value.thermal, text), "fv-note"));
        if (value.power_limit && !value.result_cache_hit) resultNotes.push(el("div", powerLimitText(value.power_limit, text), "fv-note"));
        const shared = value.shared_gpu && !value.result_cache_hit ? sharedGpuText(value.shared_gpu, text) : '';
        if (shared) resultNotes.push(el("div", shared, "fv-note"));
        if (value.keep_source_audio_failed) resultNotes.push(el("div", keepSoundText(text), "fv-note"));
        if (value.encoder_file) {
            const note = el("div", encoderFileText(value.encoder_file, text), "fv-note");
            const path = encoderFilePath(value.encoder_file);
            if (path) note.append(el('pre', path, 'fv-encoder-path'));
            resultNotes.push(note);
        }
        panel.append(...resultNotes);
        warn();
        fitPanel();
    };
    node.freevideoUpscaleResult = createSecondPassQueue(api, () => node.id, async () => { enableNode(node); return cleanOptionalPrompt(await app.graphToPrompt()); });
    node.freevideoUpscaleWork = (value, options) => upscaleWork(api, node.id, value, async () => { enableNode(node); return cleanOptionalPrompt(await app.graphToPrompt()); }, options);
    node.freevideoRegenerateResult = async value => {
        if (node.freevideoRegenerating) return;
        node.freevideoRegenerating = true;
        try { return await regenerateResult(api, node.id, value, async () => { enableNode(node); return cleanOptionalPrompt(await app.graphToPrompt()); }); }
        finally { node.freevideoRegenerating = false; }
    };
    const executed = node.onExecuted;
    node.onExecuted = function (message) {
        const result = executed?.apply(this, arguments);
        node.freevideoShowResult(message);
        return result;
    };
}

let configuringGraph = false;
let configuration = 0;
const watchedGraphs = new WeakSet();
function captureWorkflow(graph) {
    if (!graph || graph !== app.graph || promptHistoryRestoring(app)) return;
    watchPromptHistory(api, app);
    const tracker = app.extensionManager?.workflow?.activeWorkflow?.changeTracker;
    // Current ComfyUI and older installations expose different names.
    (tracker?.captureCanvasState || tracker?.checkState)?.call(tracker);
}
function trackCreationDraft(node) {
    trackPromptDraft(node, () => captureWorkflow(node.graph), () => app.extensionManager?.workflow?.activeWorkflow?.path);
}
function watchCreationGraph(graph) {
    if (!graph || watchedGraphs.has(graph)) return;
    watchedGraphs.add(graph);
    const changed = graph.on_change;
    let queued = false;
    graph.on_change = function (...args) {
        const result = changed?.apply(this, args);
        if (!configuringGraph && graph === app.graph && !queued) {
            queued = true;
            const revision = configuration;
            queueMicrotask(() => {
                queued = false;
                if (configuringGraph || graph !== app.graph || revision !== configuration || promptHistoryRestoring(app)) return;
                // graph.change() only redraws. Capture the finished edit, including
                // properties and the asynchronous media/LoRA panel updates.
                captureWorkflow(graph);
                for (const node of graph._nodes || []) {
                    if (node.comfyClass === 'FreeVideoGenerate' || node.type === 'FreeVideoGenerate') rememberPromptDraft(api, node);
                }
            });
        }
        return result;
    };
}
function syncPrompts(reset = false) {
    if (configuringGraph && reset !== true) return;
    for (const node of app.graph?._nodes || []) if (node.type === 'FreeVideoGenerate') syncReferencePrompt(node, text, reset === true);
}
window.addEventListener('freevideo-media', () => syncPrompts());

// health.js names what failed; files loaded before it queue their reports.
const health = item => (window.__freevideoHealth ||= []).push(item);
function showStudio(node) {
    try { return openStudio(node); } catch (error) { console.error('FreeVideo workspace:', error); health({type: 'error', where: 'studio', error}); }
}

const progressConnection = createProgressConnection(api, message => {
    const node = app.graph?.getNodeById(message.node);
    if (!node?.freevideoShowProgress) return false;
    if (message.task_id) {
        const rows = node.freevideoTaskProgress ||= new Map();
        rows.set(message.task_id, message);
        while (rows.size > 32) rows.delete(rows.keys().next().value);
        node.freevideoProgressTask ||= message.task_id;
        const ended = message.result || ['failed', 'cancelled'].includes(message.phase);
        if (node.freevideoProgressTask !== message.task_id) {
            if (ended) rows.delete(message.task_id);
            window.dispatchEvent(new CustomEvent('freevideo-progress', {detail: message}));
            return;
        }
        if (ended) { node.freevideoProgressTask = null; node.freevideoTaskProgress.delete(message.task_id); }
    }
    node.freevideoReportProgress?.(message);
    if (message.result) node.freevideoShowResult({freevideo_summary: [message.result]});
    else if (['failed', 'cancelled'].includes(message.phase)) {
        node.freevideoStopProgress();
        if (message.task_id) restoreRunningTask(node);
    }
    else node.freevideoShowProgress(message);
    window.dispatchEvent(new CustomEvent('freevideo-progress', {detail: message}));
});

const isGenerate = node => node?.comfyClass === 'FreeVideoGenerate' || node?.type === 'FreeVideoGenerate';
const isFreeVideoNode = id => /^FreeVideo/.test(String(app.graph?.getNodeById(id)?.comfyClass || app.graph?.getNodeById(id)?.type || ''));
// Only the FreeVideo launcher brings a workspace over a page; any other way of opening ComfyUI leaves it as it is.
const launchVisit = isLaunchVisit(globalThis.location?.search, globalThis.sessionStorage);
const inFront = freeVideoInFront(launchVisit);

// What was in front when FreeVideo's workflow came back without its generate node, for the report, which is posted in
// public: whether it is FreeVideo's own tab and workflow (yes or no), how many nodes of each type, and the names of the
// other frontend extensions. Never a file name, a path, a prompt or a value.
function frontFacts() {
    const clean = value => String(value ?? '').replace(/[^\w .:+-]/g, '').trim().slice(0, 60) || '?';
    // A group node's type carries the name the user gave the group, and a subgraph's is its id: neither is written.
    const kind = node => {
        const type = String(node.comfyClass || node.type || '');
        return /^workflow[>/]/.test(type) ? 'group node' : /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(type) ? 'subgraph' : clean(type);
    };
    const nodes = app.graph?._nodes || [], counts = new Map();
    for (const node of nodes) { const type = kind(node); counts.set(type, (counts.get(type) || 0) + 1); }
    const types = [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).slice(0, 40).map(([type, count]) => `${type} ${count}`);
    // At most 30 names, then how many more: the line stays one the user can read in the form before sending it.
    const all = [...new Set((app.extensions || []).map(row => row?.name).filter(name => typeof name === 'string' && !/^(Comfy|FreeVideo)\./.test(name)).map(clean))].sort();
    const others = all.length > 30 ? [...all.slice(0, 30), `and ${all.length - 30} more`] : all;
    const yes = value => value ? 'yes' : 'no';
    return [`FreeVideo tab in front: ${yes(app.extensionManager?.workflow?.activeWorkflow?.path === 'workflows/FreeVideo.json')}`,
        `FreeVideo workflow in front: ${yes(app.graph?.extra?.freevideo_studio === true)}`,
        `nodes in front: ${nodes.length}${types.length ? ` (${types.join(', ')})` : ''}`,
        `other frontend extensions: ${others.length ? others.join(', ') : 'none'}`];
}

// A failure here goes to the page check's card, which names the cause, says what to do, and carries the error for the report.
async function openFromMenu() {
    try {
        const node = (app.graph?._nodes || []).find(isGenerate) || await openFreeVideoWorkflow();
        if (!node) throw Object.assign(new Error('The FreeVideo workflow loaded without a FreeVideoGenerate node'), {facts: frontFacts()});
        showStudio(node);
    } catch (error) {
        console.warn('FreeVideo menu:', error);
        health({type: 'error', where: 'menu', error});
    }
}

const desktopNoticeEnabled = () => (app.extensionManager?.setting?.get?.(DESKTOP_SETTING) ?? app.ui?.settings?.getSettingValue?.(DESKTOP_SETTING) ?? true) === true;

app.registerExtension({
    name: "FreeVideo.UnifiedMedia",
    settings: [{id: DESKTOP_SETTING, name: text('Desktop notification when done', '完成时发桌面通知'),
        type: 'boolean', defaultValue: true,
        // ComfyUI calls onChange(value, undefined) while registering; only a switch from off to on is a user request.
        onChange: (value, oldValue) => { if (oldValue === false && value === true) askDesktopPermission(window, {explicit: true}); }}],
    // The one entry that stays in ComfyUI's own menu, whatever workflow is in front.
    commands: [{id: 'FreeVideo.Open', label: 'FreeVideo', function: openFromMenu}],
    menuCommands: [{path: ['Extensions'], commands: ['FreeVideo.Open']}],
    beforeConfigureGraph() { configuringGraph = true; configuration++; },
    async setup() {
        // One failing part must not take the others down; health.js shows what failed.
        for (const [where, start] of [['progress', () => progressConnection.start()], ['navigation', () => installNavigation(showStudio, agentInterfaceState(api), {openWorkflow: openFreeVideoWorkflow, recheck: () => agentInterfaceState(api)})],
            ['updates', startUpdateChecks], ['whatsnew', () => startWhatsNew({api, cn, productVersion, inFront})], ['done-notify', () => startDoneNotify({api, text, desktop: desktopNoticeEnabled, isFreeVideoNode,
                isFreeVideoWorkflow: () => (app.graph?._nodes || []).some(isGenerate)})],
            ['whitebox', () => startWhiteboxWorker({api})], ['workflow-drafts', () => clearWorkflowDrafts({persist: workflowPersist(app)})]]) {
            try { start(); } catch (error) { health({type: 'error', where, error}); }
        }
        window.addEventListener('pagehide', () => savePromptDraft(api, true));
        void savePromptDraft(api); // Retry this tab's outbox after an interrupted save.
        window.FreeVideoUI = {...window.FreeVideoUI, ready: true};
        void notifyCompatibility({inFront});
    },
    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (!ENGLISH && String(nodeData.name).startsWith('FreeVideo')) {
            const title = nodeType.prototype.getTitle;
            nodeType.prototype.getTitle = function (...args) {
                const shown = title ? title.apply(this, args) : this.title || this.constructor.title;
                return TITLE_WORDS[shown] ? text(...TITLE_WORDS[shown]) : shown;
            };
        }
        if (nodeData.name === 'FreeVideoMedia') {
            nodeData.description = text('Connect IMAGE or AUDIO outputs from generation, editing or loading nodes, or upload files. Several reference images can be connected; uploaded references come first, then connected images from top to bottom. Choose first/last frames or experimental references. Empty media means text to video.',
                '连接图片、音频或上传文件。可以连接多张参考图片，上传的素材排在前面，连接的图片按从上到下的顺序排在后面。选择首尾帧或实验性参考生成，留空则为文生视频。');
            for (const name of referenceInputs) {
                const input = nodeData.input?.optional?.[name];
                if (input) { input[1].tooltip = referenceHelp(); input[1].display_name = referenceSocket(referenceInputs.indexOf(name)); }
            }
        }
        if (nodeData.name === 'FreeVideoReference') {
            const connected = nodeType.prototype.onConnectionsChange;
            nodeType.prototype.onConnectionsChange = function (...args) { const result = connected?.apply(this, args); queueMicrotask(syncPrompts); return result; };
            return;
        }
        if (!["FreeVideoMedia", "FreeVideoGenerate", "FreeVideoLoRAStack"].includes(nodeData.name)) return;
        if (nodeData.name === "FreeVideoGenerate") nodeType.prototype.freevideoStarterPrompt = nodeData.input?.required?.text?.[1]?.default || '';
        if (nodeData.name !== "FreeVideoLoRAStack") {
            const configured = nodeType.prototype.onConfigure;
            nodeType.prototype.onConfigure = function (...args) { const result = configured?.apply(this, args); localizeNode(this); return result; };
        }
        const created = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            const result = created?.apply(this, arguments);
            if (nodeData.name !== "FreeVideoLoRAStack") queueMicrotask(() => localizeNode(this));
            this.color = '#212a37'; this.bgcolor = '#1a222e';
            if (nodeData.name === "FreeVideoMedia") mediaPanel(this);
            else if (nodeData.name === "FreeVideoLoRAStack") {
                const value = this.widgets.find(w => w.name === 'adapters');
                value.type = 'hidden'; value.computeSize = () => [0, -4]; value.draw = () => {};
                const panel = document.createElement('div'); panel.className = 'fv-panel fv-lora-panel';
                const cleanup = loraPanel(this, panel);
                this.addDOMWidget('freevideo_loras', 'freevideo_loras', panel, {serialize: false, getMinHeight: () => 180});
                const removed = this.onRemoved;
                this.onRemoved = function (...args) { cleanup(); return removed?.apply(this, args); };
                this.setSize([460, 240]);
            }
            else {
                const force = this.widgets?.find(w => w.name === 'force_regenerate');
                if (force) {
                    force.type = 'hidden'; force.computeSize = () => [0, -4]; force.draw = () => {};
                    force.value = false; force.serializeValue = () => false;
                }
                // Characters mentioned with @ travel as <Subject N> plus their definitions; the draft keeps the typed names.
                // A rewrite the box shows in short goes back in the model's sections.
                const prompt = this.widgets?.find(w => w.name === 'text');
                if (prompt) {
                    const owner = this;
                    // Replace person asks for its prefix here, where every way of running the node reads the text.
                    prompt.serializeValue = () => {
                        const continued = Boolean(owner.freevideoContinues?.());
                        // Subtitle-style time lines become H3's timed prompt; a long video made in parts keeps the typed text.
                        // A placeholder of media taken out or turned off names nothing the model is given: it is not sent.
                        const typed = withoutReferenceGaps(requestText(prompt.value, owner.properties?.freevideo_prompt_versions), mediaRows(owner), text);
                        const timed = !continued && owner.freevideoSingleRun?.() ? timedText(typed, Number(owner.widgets?.find(w => w.name === 'seconds')?.value)) : typed;
                        const body = expandCast(timed, mediaRows(owner), {continued}).text;
                        const swap = swapState(mediaNodeOf(owner));
                        return swap ? withPrefix(body, peopleOf(swap).length) : body;
                    };
                }
                const quality = this.widgets?.find(w => w.name === 'two_pass');
                if (quality) {
                    quality.label = text('Faster second pass', '二采加速');
                    quality.tooltip = text('Usually faster: generates at a lower resolution, then upscales and refines.', '通常更快：先用低分辨率生成，再放大细化。');
                }
                // The same names as the creation panel's Advanced tray.
                for (const [name, ...words] of [['base_steps', 'First-pass steps', '一采步数'], ['refine_steps', 'Second-pass steps', '二采步数']]) {
                    const steps = this.widgets?.find(w => w.name === name);
                    if (steps) {
                        steps.label = text(...words);
                        steps.tooltip = text('Changing steps may lower quality. Default: 8 first-pass and 3 second-pass steps. With other first-pass steps the video is made in one pass. Second-pass steps other than 3 must be fewer than first-pass steps.',
                            '改步数可能降低质量。默认一采 8 步、二采 3 步；一采不是 8 步时只生成一遍；二采步数不是 3 时需少于一采步数。');
                    }
                }
                if (!ENGLISH) for (const [name, label, tooltip] of INPUT_WORDS) {
                    const widget = this.widgets?.find(w => w.name === name);
                    if (!widget) continue;
                    widget.label = text(...label);
                    if (tooltip) widget.tooltip = text(...tooltip);
                }
                for (const widget of this.widgets || []) {
                    // Node and creation-panel edits use the same named draft.
                    const node = this, callback = widget.callback;
                    widget.callback = function (...args) {
                        const result = callback?.apply(this, args);
                        if (!configuringGraph) rememberPromptDraft(api, node);
                        return result;
                    };
                    widget.inputEl?.addEventListener?.('input', () => { if (!configuringGraph) rememberPromptDraft(api, node); });
                }
                trackCreationDraft(this);
                resultPanel(this);
                this.addWidget('button', text('Open creative workspace', '打开创作面板'), null, () => showStudio(this), {serialize: false});
                const removed = this.onRemoved;
                this.onRemoved = function (...args) { const value = removed?.apply(this, args); requestAnimationFrame(refreshNavigation); return value; };
                requestAnimationFrame(refreshNavigation);
            }
            return result;
        };
    },
    afterConfigureGraph() {
        pinSoon();
        syncPrompts(true);
        configuringGraph = false;
        for (const node of app.graph?._nodes || []) {
            if (node.comfyClass !== 'FreeVideoGenerate' && node.type !== 'FreeVideoGenerate') continue;
            trackCreationDraft(node);
        }
        watchCreationGraph(app.graph);
        // The host activates the target workflow after afterConfigureGraph.
        requestAnimationFrame(() => watchPromptHistory(api, app));
        progressConnection.reset();
        progressConnection.refresh();
        refreshNavigation();
        const rememberedView = preferredView();
        const node = (app.graph?._nodes || []).find(isGenerate);
        // ComfyUI is shown as it is. A FreeVideo workspace opens over it only for a visit the FreeVideo launcher
        // made (and a refresh of that tab); a click or a key in the user's own ComfyUI never brings it. The startup
        // cover follows this same decision and is always released here when the workspace will not open.
        const opens = !!node && app.graph?.extra?.freevideo_studio && rememberedView !== 'nodes' && launchVisit;
        if (!opens) { finishWorkspaceRestore(); globalThis.FreeVideoShell?.hideCover(); if (!node) collapseWorkspaces(); return; }
        const opening = rememberedView === 'editor' ? beginWorkspaceRestore() : null, epoch = configuration;
        requestAnimationFrame(async () => {
            const launch = waitForLauncherRestore(); if (launch) await launch;
            if (epoch !== configuration) return;
            if (!opening) {
                // Set up with MiniMax H3 Image alone, the app opens on Images unless Create was the last view chosen.
                if (rememberedView !== 'studio' && !(await videoModelState((path, options) => api.fetchApi(path, options))).installed) {
                    if (epoch !== configuration) return;
                    if (await openImage(node)) return;
                }
                if (epoch === configuration) showStudio(node);
                return;
            }
            try {
                const handle = await openEditorView(node, {isCurrent: () => epoch === configuration,
                    onProjectLoaded: record => opening.setName(record.name),
                    onFailure: error => health({type: 'error', where: 'editor', error})});
                if (epoch !== configuration) return;
                if (handle) { opening.cover(); await handle.ready; }
                else {
                    const studio = showStudio(node), status = studio?.querySelector?.('.fv-status');
                    if (status) {
                        const message = text('Could not complete. Try again.', '未完成，请重试');
                        status.dataset.error = 'true'; status.textContent = message;
                        status.append(issueButton(text, () => ({where: ['Open editor', '打开剪辑'], message})));
                    }
                }
            } finally { if (epoch === configuration) opening.finish(); }
        });
    },
    onNodeOutputsUpdated(outputs) {
        for (const [id, output] of Object.entries(outputs)) {
            app.graph?.getNodeById(id)?.freevideoShowResult?.(output);
        }
    },
});

api.addEventListener('executed', event => {
    const {node: nodeId, prompt_id, output, task_id} = event.detail || {};
    const node = app.graph?.getNodeById(nodeId);
    // Another task owns this node's display: its result is not this task's to show.
    if (task_id && node && node.freevideoProgressTask && node.freevideoProgressTask !== task_id) {
        node.freevideoTaskProgress?.delete(task_id); return;
    }
    if (task_id && node) { node.freevideoTaskProgress?.delete(task_id); if (node.freevideoProgressTask === task_id) node.freevideoProgressTask = null; }
    if (prompt_id && node?.freevideoShowResult && output?.freevideo_summary?.[0]) {
        node.freevideoShowResult({...output, freevideo_summary: [{...output.freevideo_summary[0], request_id: prompt_id}]});
    }
});
api.addEventListener('execution_start', () => {
    // A workflow of the user's own is running: nothing of ours stays over it.
    if (!(app.graph?._nodes || []).some(isGenerate)) collapseWorkspaces();
});
api.addEventListener('freevideo_prewarm', event => {
    const value = event.detail;
    if (value) app.graph?.getNodeById(value.node)?.freevideoShowPrewarm?.(value);
});

installTranslateGuard({lang: pageLanguage()});
installNativeErrorGuard({api, app, describe: detail => {
    const {advice} = adviceFor(createErrorReport(detail, {stage: 'execution', graph: app.graph}), text);
    return [advice.title, advice.summary].filter(Boolean).join('\n');
}});
api.addEventListener('execution_error', event => {
    // An upstream loader/media node can stop FreeVideo before its own node is
    // entered. Retain that error even while the creative workspace is closed.
    for (const node of app.graph?._nodes || []) {
        if (!node.freevideoShowFailure) continue;
        const pending = [node], seen = new Set();
        while (pending.length) {
            const current = pending.pop();
            if (!current || seen.has(String(current.id))) continue;
            seen.add(String(current.id));
            for (const input of current.inputs || []) {
                const link = input.link != null ? node.graph?.links[input.link] : null;
                if (link) pending.push(node.graph?.getNodeById(link.origin_id));
            }
        }
        if (!seen.has(String(event.detail?.node_id))) continue;
        const task = event.detail?.task_id;
        if (task) {
            // A failure of one task is not a failure of another task on the same node.
            if (node.freevideoProgressTask && node.freevideoProgressTask !== task) { node.freevideoTaskProgress?.delete(task); continue; }
            node.freevideoTaskProgress?.delete(task);
            if (node.freevideoProgressTask === task) node.freevideoProgressTask = null;
            node.freevideoShowFailure(event.detail);
            restoreRunningTask(node);
        } else node.freevideoShowFailure(event.detail);
    }
});
api.addEventListener('executing', event => {
    const id = typeof event.detail === 'object' ? event.detail?.node : event.detail;
    const task = typeof event.detail === 'object' ? event.detail?.task_id : undefined;
    if (id == null && task) {
        // One task ending is not the end of the others on the same node.
        for (const node of app.graph?._nodes || []) {
            const rows = node.freevideoTaskProgress, shown = node.freevideoProgressTask;
            rows?.delete(task);
            if (shown === task) {
                node.freevideoProgressTask = null;
                node.freevideoStopProgress?.();
                restoreRunningTask(node);
            } else if (!shown && !rows?.size) node.freevideoStopProgress?.();
        }
    } else if (id != null) {
        const node = app.graph?.getNodeById(id); node?.freevideoClearFailure?.();
        if (!node?.freevideoProgress) node?.freevideoShowProgress?.({label: text('Preparing video', '正在准备视频'), reset: true, new_request: true});
        progressConnection.refresh();
    } else for (const node of app.graph?._nodes || []) node.freevideoStopProgress?.();
});

// Show the progress of a task that is still running on this node, if any.
function restoreRunningTask(node) {
    const rows = node.freevideoTaskProgress;
    if (!rows?.size || !node.freevideoShowProgress) return false;
    const [task, message] = [...rows].pop();
    node.freevideoProgressTask = task;
    node.freevideoShowProgress(message);
    return true;
}

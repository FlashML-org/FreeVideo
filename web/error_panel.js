// Shared by the Studio and graph view. Text only; never render exception HTML.
import { holdNames, holdShortWordsIn, pageLanguage, plainText } from './i18n.js';
import {readOtherUsage, otherUsageText} from './other_usage.js';
import {pageRepair, repairAction, repairButton} from './repair_hint.js';
import {detectBrowserExtension, browserExtensionAdvice, extensionSteps, isNetworkTypeError, connectionLostText, engineNotRunning, engineNotRunningText, engineNotResponding, engineNotRespondingText, isRequestTimeout, requestTimeoutText, requestTimeoutAction} from './browser_extension.js';
import {SAMPLING_EFFORTS, STEP_CACHES, UPSCALE_FACTORS, tableLevel} from './sampling_effort.js';
import {failureIssue, failureStage} from './failure_issue.js';
import {engineExitForReport, knownLoopStalls, stoppedFromLauncher, stoppedFromLauncherText, awayForKind, awayText} from './engine_exit.js';
import {BUSY_TASKS, ownBusyTask} from './busy_tasks.js';
import {focusReportTip, hideReportTip, reportIssue, showReportTip, reportFetchError, saveReport, REPORT_GONE} from './report_issue.js';
import { skin } from './glass/library.js';
import {MEDIA_ROW_OPTIONS, NODE_OPTIONS} from './node_options.js';
const reports = new WeakSet();
const captured = new WeakMap();
const diagnosticReports = new WeakSet();
const scalar = value => typeof value === 'string' ? value : typeof value === 'number' ? String(value) : '';
const list = value => Array.isArray(value) ? value : [];
const record = value => value && typeof value === 'object' && !Array.isArray(value) ? value : {};

// The engine's own messages for errors people can fix themselves.
const PLAIN_ERRORS = [
    {key: 'engine-busy', message: 'Setup, testing or generation is already using this installation/GPU lock. Retry after it finishes.',
        title: ['FreeVideo is busy with another task', 'FreeVideo 正在处理另一个任务'],
        summary: ['Try again when it finishes. If nothing else is running, close duplicate FreeVideo instances, then try again.',
            '请在它完成后重试。若没有其他任务在进行，请关闭重复运行的 FreeVideo 后重试。']},
    {key: 'continuation-missing', message: 'The previous video lacks the data needed to extend it. Generate it again with this version of FreeVideo.',
        title: ['This video cannot be extended', '这个视频暂时不能接着生成'],
        summary: ['Generate the previous video again, then extend it.', '请重新生成上一段视频，再接着生成。']},
    {key: 'continuation-short', message: 'The previous video is too short to extend; it needs to be at least 1.7 s long.',
        title: ['The previous video is too short', '上一段视频太短'],
        summary: ['Choose a video that is at least 1.7 seconds long.', '请选择至少 1.7 秒的视频。']},
    {key: 'continuation-unreadable', message: 'The previous video cannot be read.',
        title: ['The previous video cannot be read', '无法读取上一段视频'],
        summary: ['Choose an MP4 video that plays normally.', '请选择能正常播放的 MP4 视频。']},
    {key: 'continuation-rate', message: "The previous video's frame rate is too low to extend; it needs at least 10 frames per second.",
        title: ["The previous video's frame rate is too low", '上一段视频帧率太低'],
        summary: ['Choose a video with at least 10 frames per second.', '请选择每秒至少 10 帧的视频。']},
    {key: 'continuation-size', message: 'Use the same aspect ratio as the previous video.',
        title: ['The two videos have different aspect ratios', '两段视频的画面比例不同'],
        summary: ['Choose a video size with the same aspect ratio as the previous video.', '请选择与上一段视频比例相同的画面大小。']},
    {key: 'continuation-route', message: 'Extend from video cannot be used with these settings. Extending a video needs an NVIDIA GPU or a Mac. To make a new video, clear "Extend from video".',
        title: ['This computer can\'t extend a video', '这台电脑无法接着生成视频'],
        summary: ['Extending a video needs an NVIDIA GPU or a Mac. To make a new video, clear "Extend from video".', '接着生成视频需要 NVIDIA 显卡或 Mac。要生成新视频，请清空“接着生成”。']},
    {key: 'continuation-passes', message: 'Extend from video cannot be used with these settings. Turn on "Faster second pass" and turn off the first-pass preview.',
        title: ['Extending needs the faster second pass', '接着生成需要二采加速'],
        summary: ['Turn on "Faster second pass" and turn off the first-pass preview.', '请打开“二采加速”，并关闭先出预览。']},
    {key: 'continuation-refine', message: 'Extend from video cannot be used with these settings. Clear either "Second pass of preview" or "Extend from video".',
        title: ['An extended part is made in full', '接着生成时会完整生成这一段'],
        summary: ['Clear either "Second pass of preview" or "Extend from video".', '请清空“继续二采”或“接着生成”其中一项。']},
    {key: 'continuation-media', message: 'Extend from video cannot be used with these settings. Use images as references, and remove video, audio and pre-encoded inputs.',
        title: ['An extended part takes image references only', '接着生成时只能用图片参考'],
        summary: ['Use images as references, and remove video, audio and pre-encoded inputs.', '参考素材只用图片，请移除视频、音频参考和预编码输入。']},
    // Only the Mac engine still refuses keyframes next to references; elsewhere they become still guides.
    {key: 'media-mixed-layout', message: 'Reference and first/last keyframe layouts cannot be mixed in one request on this Mac; keep one of the two',
        title: ['Use references or first and last frames', '参考素材与首尾帧请选其一'],
        summary: ['On a Mac, references and first, middle or last frames cannot be used together. Turn off or remove the media you are not using, then generate again.', '在 Mac 上，参考素材和首尾帧只能用其中一种。请关闭或移除本次不用的素材，再重新生成。']},
    {key: 'audio-original-passes', prefixes: ['audio_original_passes:'],
        title: ['This audio needs the faster second pass', '这段音频需要二采加速'],
        summary: ['Turn on "Faster second pass" or set the audio to "Reference".', '请打开“二采加速”，或把音频改选“参考”。']},
    {key: 'audio-original-route', prefixes: ['audio_original_route:'],
        title: ['"Use as is" is not available here', '这里还不能用“原样使用”'],
        summary: ['Set the audio to "Reference".', '请把音频改选“参考”。']},
    {key: 'audio-use-unconnected', message: 'Connect audio before selecting Use as is',
        title: ['No audio is connected', '未接入音频'],
        summary: ['Connect audio to "Reference audio" on the "FreeVideo · Media" node, or set "Audio use" to "reference". To use added audio as is, choose "Use as is" on its card.',
            '请把音频接到“FreeVideo · 素材”节点的“参考音频”，或把“音频用途”改为“参考”。已添加的音频要原样使用时，请在它的卡片上选“原样使用”。']},
    {key: 'chain-too-long', prefixes: ['One continuous shot can have up to '],
        title: ['This shot has too many parts', '这个镜头的段数太多'],
        summary: ['Choose a shorter duration, or add the next shot in Edit.', '请缩短时长，或在剪辑视图中添加下一个镜头。']},
    {key: 'continuation-frames', message: 'Frame count must be 5 + 17n and at least 39 (39, 56, 73, 90, ...).',
        aliases: ['Frames must be 0 to use Duration, or 5 + 17n and at least 39 (for example, 39, 56, 141 or 243). The total includes 22 overlap frames when continuing.'],
        title: ['Choose a supported frame count', '请选择支持的帧数'],
        summary: ['Set \"Total frames\" to 0 to follow the duration.', '请把“帧数”设为 0，按时长生成。']},
    {key: 'continuation-file', message: 'Choose an existing MP4 video using its absolute path.',
        aliases: ['Continue from must be an MP4 path without ".." or a drive-relative path.'],
        title: ['Choose the previous video', '请选择上一段视频'],
        summary: ['Select an existing MP4 video generated by FreeVideo, kept inside its output or input folder.', '请选择 FreeVideo 生成且仍存在的 MP4 视频，并把它放在 FreeVideo 的输出或输入文件夹内。']},
    {key: 'reference-too-short', message: 'The reference video is too short; it needs to be at least about 1 s long.',
        title: ['The reference video is too short', '参考视频太短'],
        summary: ['It needs to be at least about 1 s long. Choose a longer video.', '参考视频至少需要约 1 秒，请换一段更长的视频。']},
    {key: 'video-no-picture', message: 'No picture could be read from this video file. Choose another video.',
        title: ['This video could not be read', '无法读取这个视频'],
        summary: ['No picture could be read from this video file. Choose another video.', '无法从这个视频文件里读出画面，请换一个视频。']},
    {key: 'lora-unusable', message: 'This LoRA was not trained for the FreeVideo model and cannot be used.',
        prefixes: ['LoRA target/shape incompatible with this VDN model', 'Full-difference LoRA target/shape incompatible with this VDN model',
            'Unsupported LoRA tensor (no patches are ignored): ', 'Adapter contains no LoRA factors', 'Expected matching 2-D LoRA factors', 'Incomplete LoRA pair'],
        title: ['This LoRA cannot be used', '此 LoRA 无法使用'],
        summary: ['This LoRA is not made for the FreeVideo model. Turn it off or remove it, then generate again.', '此 LoRA 不适用于 FreeVideo 的模型。请关闭或移除后重新生成。']},
    {key: 'lora-missing', message: 'This LoRA is not in your ComfyUI loras folders.', prefixes: ['The LoRA "', 'The selected LoRA file is not in your ComfyUI loras folders', 'The selected LoRA file is not a .safetensors file'],
        aliases: ['Select an available safetensors LoRA from your ComfyUI model folders'],
        title: ['The selected LoRA file could not be found', '未能找到所选的 LoRA 文件'],
        summary: ['The LoRA file was removed, renamed or is not a .safetensors file. Choose another LoRA or turn this one off, then generate again.',
            '该 LoRA 文件已被移除、改名，或不是 .safetensors 格式。请选择其他 LoRA，或关闭这一项后重新生成。']},
    {key: 'lora-acceleration', message: 'This acceleration LoRA was made for the original model and cannot be used. The FreeVideo model is already accelerated and does not need one.',
        title: ['This LoRA cannot be used', '此 LoRA 无法使用'],
        summary: ['The FreeVideo model is already accelerated and does not need an acceleration LoRA. Turn this LoRA off or remove it, then generate again.',
            'FreeVideo 的模型已经加速，无需加速 LoRA。请关闭或移除此 LoRA 后重新生成。']},
    {key: 'lora-alpha', message: 'This LoRA stores one alpha value for layers of different ranks, so its strength cannot be determined. Use a copy that stores an alpha for every layer, or one with the same rank on every layer.',
        prefixes: ['This LoRA stores one alpha value for layers of different ranks'],
        title: ['This LoRA cannot be used', '此 LoRA 无法使用'],
        summary: ['The strength information in this LoRA file is incomplete, so FreeVideo cannot determine its strength. Turn it off or remove it, then generate again, or use another version of this LoRA.',
            '此 LoRA 文件记录的强度信息不完整，FreeVideo 无法确定它的强度。请关闭或移除后重新生成，或换用这个 LoRA 的其他版本。']},
    {key: 'lora-int8', message: 'This LoRA changes parts of the model that the int8 version cannot merge yet, so it cannot be used for now. LoRAs that change only linear layers work.',
        title: ['This LoRA cannot be used', '此 LoRA 无法使用'],
        summary: ['This LoRA changes parts of the model that FreeVideo does not support yet. Turn it off or remove it, then generate again.',
            '此 LoRA 改动了模型中 FreeVideo 暂不支持的部分。请关闭或移除后重新生成。']},
    {key: 'fa4-update', message: 'The attention speed-up component on this computer could not be prepared.',
        // The sentence before the engine prepared the component by itself (0.7.1 and earlier).
        aliases: ['The attention speed-up component on this computer needs an update. Run freevideo setup --fa4-guard in a terminal, then restart FreeVideo.'],
        title: ['Runtime components need updating', '运行组件需要更新'],
        // No terminal command on the card, as the 0.7 card (app/src/failure/advice.ts). This page has no Retry
        // key; like every card here without a next step of its own, it ends with the page's line to try again or send the
        // report (4xZ: by the keys this page has).
        summary: ['Runtime components need updating, and FreeVideo could not finish.', '运行组件需要更新，FreeVideo 未能完成。']},
    {key: 'duration-too-short', message: 'The video must be at least 1.625 s long.',
        title: ['The video is too short', '视频时长太短'],
        summary: ['The video must be at least 1.625 s long.', '视频时长不能短于 1.625 秒。']},
];

// The engine raises these exact sentences as the whole message. Only its first
// line counts (after an optional "ValueError: "), or the line right under the
// worker's "FreeVideo generation failed" header, so an input echoed inside or
// below another error, even one line of a longer prompt, never turns into this advice.
// Optional "Lock file open:" diagnostic lines follow the engine-busy cause; keep
// matching its exact first line, so those details cannot become a new signature.
function knownError(text) {
    const lines = String(text).slice(0, 65536).split(/\r?\n/).map(line => line.trim()).filter(Boolean);
    const index = /^FreeVideo generation failed(?: \(exit -?\d+\))?$/.test(lines[0] ?? '') ? 1 : 0;
    // Under the header the engine puts the child's last error first as "Cause: <error>" (failure_details),
    // so that line counts the same as the bare error; the same words as a first line stay typed text.
    const first = lines[index] ?? '';
    const line = (index && /^Cause:\s/.test(first) ? first.replace(/^Cause:\s*/, '') : first)
        .replace(/^(?:[A-Za-z_][\w.]*(?:Error|Exception)|(?:[\w.]+\.)?SamplingTableUnavailable):\s*/, '');
    if (line.startsWith('SAMPLING_TABLE_UNAVAILABLE: ')) {
        try {
            const d = JSON.parse(line.slice('SAMPLING_TABLE_UNAVAILABLE: '.length));
            if (Number.isInteger(d.base_steps) && d.base_steps >= 1
                && typeof d.two_pass === 'boolean' && Number.isInteger(d.refine_steps) && d.refine_steps >= 0 && d.refine_steps <= 31
                && Number.isSafeInteger(d.missing_bytes) && d.missing_bytes > 0 && typeof d.decimal_sizes === 'boolean'
                && Array.isArray(d.available) && d.available.every(i => Number.isInteger(i) && i >= 0 && i <= 3)
                && (d.step_cache === undefined || STEP_CACHES.includes(d.step_cache))
                && (d.scale === undefined || UPSCALE_FACTORS.includes(d.scale)) && (d.upscale === undefined || d.upscale === true)
                && (d.references === undefined || d.references === 'audio' || d.references === 'images'))
                return {kind: 'sampling-table', base_steps: d.base_steps, two_pass: d.two_pass, refine_steps: d.refine_steps,
                    missing_bytes: d.missing_bytes, decimal_sizes: d.decimal_sizes, available: [...new Set(d.available)].sort(),
                    ...(d.step_cache ? {step_cache: d.step_cache} : {}), ...(d.scale && d.scale !== 2 ? {scale: d.scale} : {}),
                    ...(d.upscale ? {upscale: true} : {}), ...(d.references ? {references: d.references} : {})};
        } catch { /* Malformed metadata stays in technical details. */ }
    }
    return PLAIN_ERRORS.find(error => line === error.message || error.aliases?.includes(line)
        || error.prefixes?.some(prefix => line.startsWith(prefix)))?.key ?? null;
}

// The media node's own check (comfy_assets.resolve_assets) names a file that is no longer in ComfyUI's
// input folder. Only ComfyUI's custom-validation entry counts, so typed text quoting the sentence never does.
// Returns the file's name, or null. A part of a long video carries the entry after its message (comfy_chain).
function missingMedia(detail) {
    if (reports.has(detail)) return null;   // A saved report holds no chosen input.
    let nodes = record(record(detail?.response).node_errors ?? detail?.node_errors);
    const part = /^Prompt outputs failed validation; (\{.*\})$/s.exec(typeof detail === 'string' ? detail : scalar(detail?.message));
    if (!Object.keys(nodes).length && part) {
        try { nodes = {part: JSON.parse(part[1])}; } catch { /* not the part's entry */ }
    }
    for (const node of Object.values(nodes)) for (const reason of list(node?.errors)) {
        const found = reason?.type === 'custom_validation_failed'
            && /^\w+ - Upload or select the missing media file: (.+)$/s.exec(scalar(reason.details));
        if (found) return found[1].split(/[\\/]/).filter(Boolean).at(-1) || '';
    }
    return null;
}

// Precomputed tables installed with the video model: missing, truncated or damaged.
export const modelTableDamaged = text => /AdaLN table integrity failure|AdaLN table (?:schedule length|shape or dtype) mismatch|(?:Truncated|Invalid) AdaLN tensor|Truncated or oversized AdaLN tensor payload|(?:Incomplete|Nonfinite) AdaLN model asset/i
    .test(String(text).slice(0, 65536));

// A permission error counts as the output folder's only when the path it names is not a model or cache file.
export function outputNotWritable(text) {
    const value = String(text).slice(0, 65536);
    return /PermissionError|Permission denied|Read-only file system|\[Errno (?:13|30)\]/i.test(value)
        && !/models?[\\/]|cache|\.(?:safetensors|gguf|bin|pt)\b|manifest\.json/i.test(value);
}

export function errorText(detail) {
    if (typeof detail === 'string') return detail;
    if (reports.has(detail)) return detail.details;
    const response = record(detail?.response);
    const error = response.error ?? detail?.error;
    const rows = [scalar(error?.message) || scalar(error) || scalar(response.message)
        || scalar(detail?.exception_message) || scalar(detail?.message) || 'FreeVideo generation failed.'];
    if (scalar(detail?.node_id)) rows.unshift(`Node ${scalar(detail.node_id)} (${scalar(detail.node_type) || 'unknown'}):`);
    if (scalar(detail?.exception_type)) rows.unshift(detail.exception_type);
    if (scalar(error?.details)) rows.push(error.details);
    if (scalar(detail?.details)) rows.push(detail.details);
    for (const [id, node] of Object.entries(record(response.node_errors ?? detail?.node_errors))) {
        rows.push(`Node ${id} (${scalar(node?.class_type) || 'unknown'}):`);
        for (const reason of list(node?.errors))
            rows.push('  - ' + [scalar(reason?.message), scalar(reason?.details)].filter(Boolean).join(': '));
    }
    const trace = list(detail?.traceback).map(scalar).join('') || scalar(detail?.traceback) || scalar(detail?.stack);
    if (trace) rows.push('', trace);
    return rows.join('\n');
}

// Scripts written without spaces between words (Myanmar, Hangul, Khmer, CJK, kana,
// Thai, Lao and others): a short input in one is removed at any position. The same
// ranges are in freevideo_engine/diagnostics.py (NO_WORD_BOUNDARY_RANGES); a test
// compares the two.
const NO_WORD_BOUNDARY = /[\u0e00-\u0eff\u1000-\u109f\u1100-\u11ff\u1780-\u17ff\u19e0-\u19ff\u2e80-\u2fdf\u3005-\u3007\u3021-\u3029\u3038-\u303b\u3040-\u30ff\u3130-\u318f\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\ua960-\ua97f\ua9e0-\ua9ff\uaa60-\uaa7f\uac00-\ud7ff\uf900-\ufaff\uff66-\uff9f\uffa0-\uffdc\u{1b000}-\u{1b16f}\u{20000}-\u{3134f}]/u;
const WORD_CHARACTER = /^[\p{L}\p{N}_]$/u;
// The report rules shared with the engine (long_paths.EMAIL, long_paths.AUTHORIZATION): an email address
// on its own, a user name in any script ("icon@2x.png" and "git@host:org/repo" are not addresses), and an
// authorization value of any kind, quoted (also with escaped quotes) to its quote.
const EMAIL = /(?<![\p{L}\p{N}_.+%-])(?!git@)[\p{L}\p{N}_.+%-]+@(?!\d+x\.)[\p{L}\p{N}_-]+(?:\.[\p{L}\p{N}_-]+)*\.\p{L}{2,}(?!\p{L})/gu;
// A path runs to the end of its line or quote, spaces and brackets included, as feedback.PATH reads it: a folder
// named "Name (Work)" or "a, b" leaves nothing of the path behind. What follows the file name in its last part
// comes back (pathRemoved), so the sentence after a file stays.
const PATH_REST = String.raw`[^\r\n"'<>|]+`;
const FILE_URL = new RegExp(String.raw`(^|[^A-Za-z0-9_\/])file:(?:\/\/[^\/\s<>"']*)?(?:\/+|(?=[A-Za-z]:[\\/]))(${PATH_REST})?`, 'gi');
// A sentence the service writes about one field of a request starts with the field's place ("/media/references must be
// only pictures ..."), which is no file. Every part of it is one of these names or a number, so no word but these can be
// left, and one of the ways such a sentence goes on follows: a mounted folder ("/media/<user>") is still a path.
// The same names are long_paths.FIELD_NAMES (tests/test_report_field_names.py).
const FIELD_NAMES = `
    abandon action active activity adapters add_trigger_words adjust after agent align allow allow_empty_prompt also anchor answer api approve args aside
    asked aspect at attach attachment attachments audio axis b base_revision base_steps beats before blend block_seconds blocking blur bottom builtin
    by bytes c1 c2 camera cancel canvas canvases capabilities caption captions card cards cascade cast catalog changes character characters chat
    client client_id clip clip_id clip_ids clips code color columns confirm confirmations connect content context contiguous continue continue_from
    continuity contrast copyOf count crop cues current cursor cuts cx cy data_base64 declined degrees delete deleted depth description detail digest direction
    director disconnect do document documents drama earlier early_steps edge edit editor editor_project enabled end end_sample episode error
    estimate_s estimate_seconds events expand exposure extend face facing fallback feather feet file file_names files fill first first_frame_reference
    flag flipX flipY font force_regenerate format fps frame frames framing freevideo freevideo_enhance from from_job gap gpu guide guides h hardness
    height hello highlights hue id ids image images imports inbox index inputs inspect invert items job jobs keep keep_dialogue_volume keep_inputs
    keep_source_audio key kind l label lan lang language last lay layer layer_id layers left level level_must level_set_aside library limit line
    lineHeight line_height lines link links list locate locked login loras margin mask mask_of material max_tokens media megapixels message metadata
    mid middle missing mode model music name near new next nh node noise note notes now nw objects offset op opacity operations ops order origin
    original_name original_text other outline output owner part part_prompts parts password patch path people picture pieces pixel_op place plan playhead
    plugin plugins port position poster prefix preset presets preview production project projects prompt prop proposal pts publishing purge q quality query
    question questions queue quiet r radius ran range rate ratio readme reason recipe recognition rect ref reference references refine_from
    refine_steps refs region release release_gpu_after reload remove rename replace reset reshoot_seconds restore resume revises revision revisions
    right rotate rotation run running sampling saturation save say scale scene scene_image schema scope screenplay script seconds seed segment
    segments selection sentence separate_first session sessions set setting settings shadow shadows shape sharpen sheet shelves shot shots showcase
    since single size skills snapshot sound source source_size sources speaker src stage start start_sample state status step_cache stop strength
    stroke stroke_width subject summary system t take takes takes_per_shot target target_seconds task temperature text text_height then thumbnail
    thumbs tier tint title to tolerance tool top total_seconds track transition transition_seconds try ttl_s turn two_pass type types u until
    upscale_factor upscale_to upto url use v v1 value version via vibrance video video_model vignette visible voice voice_only w wait weight what
    which whitebox who why width words work works wrote ws x y zoom`;
const FIELD_NAME = FIELD_NAMES.trim().split(/\s+/).join('|');
const FIELD_PLACE = String.raw`\/(?:${FIELD_NAME})(?:\/(?:\d{1,4}|${FIELD_NAME}))*`;
// An error's own text names the field twice: "/seed: /seed must be ...".
const REQUEST_FIELD = String.raw`${FIELD_PLACE}(?:: ${FIELD_PLACE})? (?:must (?:be|contain|name|use)|needs (?:an?|action,)|has unsupported) `;
// What the system says of a file that failed, at the end of the line that names it (long_paths.FILE_REASONS): the words
// go with the path, as a folder may be named anything; which of these it was stays, as a fixed word of ours.
const FILE_REASONS = [
    ['no_permission', String.raw`Permission denied|Access is denied|Operation not permitted`],
    ['not_found', String.raw`No such file or directory|cannot find the (?:file|path)(?: specified)?|does not exist`],
    ['disk_full', String.raw`No space left on device|not enough (?:disk )?space(?: on the disk)?`],
    ['read_only', String.raw`Read-only file system|is write[- ]protected`],
    ['in_use', String.raw`being used by another process|Text file busy|Device or resource busy`],
    ['name_too_long', String.raw`File ?name too long|filename or extension is too long`],
    ['not_writable', String.raw`(?:is )?not writable`],
    ['read_failed', String.raw`Input/output error|I/O device error`],
];
const FILE_REASON_AT_END = new RegExp(String.raw`(?:^|[\s:(])(?:${FILE_REASONS.map(row => `(${row[1]})`).join('|')})[.)]*\s*$`, 'i');
// The words are for the report: the card on the screen says what to do in a person's words, without them.
const FILE_REASON_WORD = new RegExp(`(<PATH REMOVED>) \\((?:${FILE_REASONS.map(row => row[0]).join('|')})\\)`, 'g');
const fileReason = (removed) => {
    const found = FILE_REASON_AT_END.exec(removed.slice(-120));
    return found ? ` (${FILE_REASONS[found.slice(1).findIndex(Boolean)][0]})` : '';
};
const LOCAL_PATH = new RegExp(String.raw`(^|[^A-Za-z0-9_:/<]|:(?=[A-Za-z]:[\\/]|\\\\|\/[A-Za-z_]))(\.\/(?:setup\.sh|test\.sh|freevideo)(?![\w\/\\-]|\.\w)|\.{1,2}\/(?:${PATH_REST})?|(?:[A-Za-z]:[\\/]|\\\\[^\\/\s]+[\\/]|(?!${REQUEST_FIELD})\/(?![\/\s]))${PATH_REST})`, 'gm');
// feedback.FILE_TYPES: the file types a report names. After one of them, in one case (.mp4, .MP4), the words that
// follow come back ("x.mp4: denied", "x.txt (it was moved).", "[C:\\x.log] ok"). Any other ".word" is part of a
// folder name ("jonq.smith files", "my.trip to x", "Mr.Smithsonian Vacation"), and the path goes whole.
const FILE_TYPES = [
    'mp4', 'mov', 'mkv', 'webm', 'avi', 'm4v', 'gif', 'png', 'jpg', 'jpeg', 'webp', 'bmp', 'tif', 'tiff', 'wav',
    'mp3', 'flac', 'ogg', 'm4a', 'aac', 'srt', 'safetensors', 'ckpt', 'pt', 'pth', 'bin', 'gguf', 'onnx', 'parquet',
    'npz', 'npy', 'pkl', 'pickle', 'msgpack', 'sqlite', 'sqlite3', 'db', 'h5', 'txt', 'log', 'json', 'jsonl',
    'yaml', 'yml', 'toml', 'ini', 'cfg', 'csv', 'md', 'html', 'xml', 'py', 'pyd', 'pyc', 'js', 'mjs', 'ts', 'cu',
    'cuh', 'dll', 'so', 'dylib', 'exe', 'msi', 'sh', 'ps1', 'bat', 'cmd', 'whl', 'zip', 'tgz', 'gz', 'tar', 'xz',
    '7z', 'part', 'tmp', 'bak', 'dmg', 'appimage',
];
// A shared library may carry its version (libcudart.so.12). A type in mixed case ("Clip.Mp4") is no file type: on
// Linux a folder name may hold a colon ("Clip.Mp4: Jonq"), so the words after it would be a name.
const AFTER_FILE_NAME = new RegExp(String.raw`\.(?:${[...FILE_TYPES, ...FILE_TYPES.map(type => type.toUpperCase()), String.raw`so(?:\.\d+)+`, String.raw`SO(?:\.\d+)+`].join('|')})(?=[\s:,;)\]])`);
// feedback.WORDS_AFTER_FILE: the words after a file name come back only when punctuation starts them (": denied",
// ", retry"). "x.mp4 copied" and "x.txt (it was moved)." go whole with the path, like a folder named "movie.part two"
// or "movie.part (Jonq parts).".
const WORDS_AFTER_FILE = /^[:,;)\]]/;
// A Windows error code that ends the path's line ("...: Access is denied. (os error 5)"): the code stays, the system's
// words before it go with the path.
const WINDOWS_CODE_AT_END = /(\((?:os error|WinError) \d+\)|\[WinError \d+\])\s*$/i;
// long_paths.USER_FOLDER_PARENTS and _SHARE_FOLDER: a last part that is a user's own folder goes whole, even when its
// name looks like a file ("J.R Smith").
const USER_FOLDER_PARENTS = new Set(['users', 'home', 'homes', 'documents and settings', 'profiles', 'profiles$',
    'users$', 'home$', 'homes$']);
const SHARE_FOLDER = /^[\\/]{2}[^\\/]+[\\/]+[^\\/]+(?:[\\/]+[^\\/]+)?$/;
const endsAtUserFolder = path => {
    const text = path.replace(/[\\/]+$/, '').replace(/^[\\/]{2}[?.][\\/](?:unc[\\/])?/i, found => /unc/i.test(found) ? '\\\\' : '');
    const parts = text.split(/[\\/]+/);
    return (parts.length >= 2 && USER_FOLDER_PARENTS.has(parts[parts.length - 2].toLowerCase())) || SHARE_FOLDER.test(text);
};
// The placeholder for a path, and the words after the file name in its last part (feedback._place).
// A path that is not a Windows drive or share path (/home/..., ./x, file:///home/...): a folder name there may hold a
// colon ("clip.mp4: Jonq"), so words after a colon do not come back. The feedback summary keeps them
// ("libcudart.so.12: cannot open ..."): its baseline always kept them and this one always removed them, so neither
// side leaves more than it did before.
const WORDS_AFTER_FILE_POSIX = /^[,;)\]]/;
// A compiler's line (and column) right after a file name on a Windows drive or share path ("x.cu(42): warning ...",
// MSVC and nvcc): a Windows folder name holds no colon, so what follows is the reason, whatever the file type.
const COMPILER_LINE = /\.[A-Za-z0-9]{1,12}(?=\(\d+(?:,\d+)?\):)/;
const pathRemoved = (path, posix) => {
    const code = path.match(WINDOWS_CODE_AT_END);
    if (code) return '<PATH REMOVED> ' + code[1];
    const last = path.split(/[\\/]/).pop();
    const line = posix || endsAtUserFolder(path) ? null : last.match(COMPILER_LINE);
    if (line) return '<PATH REMOVED>' + last.slice(line.index + line[0].length);
    const name = endsAtUserFolder(path) ? null : last.match(AFTER_FILE_NAME);
    const words = name ? last.slice(name.index + name[0].length) : '';
    return '<PATH REMOVED>' + ((posix ? WORDS_AFTER_FILE_POSIX : WORDS_AFTER_FILE).test(words) ? words : fileReason(path));
};
// A picture, clip or sound a person named (long_paths.media_names_removed): in the report its kind and the reason stay,
// the name does not. The files FreeVideo writes itself keep theirs.
const MEDIA_EXT = '(?:png|jpe?g|webp|gif|bmp|tiff?|heic|heif|avif|mp4|m4v|mov|mkv|webm|avi|flv|wmv|wav|mp3|flac|m4a|aac|ogg|opus)';
const OWN_MEDIA_STEM = /^(?:video|first|last|preview|audio|output|frame[_-]?\d+|reference-\d{2}|part-\d+)$/i;
const mediaName = (stem, ext) => !stem || OWN_MEDIA_STEM.test(stem) ? stem + ext : '<FILE>' + ext;
// A list is taken from "[" to the next "]" on its line and then looked into: one pattern that does both at once takes
// the cube of the length of a long line with many "[" and no "]" (long_paths.file_lists_removed does the same).
const BRACKETED = /\[[^\]\n]*\]?/g;
const LISTED_MEDIA = new RegExp('\\.' + MEDIA_EXT + '[\'"]', 'i');
const removeFileLists = text => text.replace(BRACKETED, list => list.endsWith(']') && LISTED_MEDIA.test(list) ? '[<FILES REMOVED>]' : list);
const INVALID_MEDIA_FILE = /(\bInvalid (?:image|audio|video|media|input) file: )[^\n]+/gi;
// A quote ends a name only as itself ("Bob's cat.png" is one name); the pairs of long_paths._QUOTES.
const QUOTED_MEDIA_NAMES = [['"', '"', '[^"\\n<>]'], ["'", "'", "(?:[^'\\n<>]|(?<=[\\p{L}\\p{N}_])'(?=[\\p{L}\\p{N}_]))"], ['`', '`', '[^`\\n<>]'],
    ['“', '”', '[^“”\\n<>]'], ['‘', '’', '[^‘\\n<>]'], ['«', '»', '[^«»\\n<>]'], ['„', '[“”]', '[^„“”\\n<>]'],
    ['「', '」', '[^「」\\n<>]'], ['『', '』', '[^『』\\n<>]'], ['《', '》', '[^《》\\n<>]'], ['＂', '＂', '[^＂\\n<>]']]
    .map(([open, close, inside]) => new RegExp('(' + open + '\\s?)(' + inside + '{1,200}?)(\\.' + MEDIA_EXT + ')(\\s?' + close + ')', 'giu'));
// FreeVideo's own sentences around a name (long_paths.MEDIA_AFTER_SENTENCE and the two beside it).
const MEDIA_AFTER_SENTENCE = new RegExp('(\\b(?:No such media file|Upload the media file first|Local file not found|Not a relative path|Path leaves the folder|File not found): )'
    + '(?![/\\\\<]|[A-Za-z]:|\\.{1,2}[/\\\\])([^"\\n<>:]{1,300}?)(\\.' + MEDIA_EXT + ')(?=[ \\t]*(?:$|["\'}\\]),;]))', 'gim');
const MEDIA_CANNOT_READ = new RegExp('(\\bCannot read (?:image )?)([^"\\n<>/\\\\]{1,200}?)(\\.' + MEDIA_EXT + ')(?=:)', 'gi');
// What a log writes before its sentence: a time, a level.
const LINE_START = '(?:\\[?(?:\\d{4}-\\d\\d-\\d\\d[ T])?\\d\\d:\\d\\d:\\d\\d(?:[.,]\\d{1,9})?Z?\\]? )?'
    + '(?:\\[?(?:DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL)\\]?:? )?';
const MEDIA_BEFORE_SENTENCE = new RegExp('((?:^[ \\t]*|(?<=["\']))' + LINE_START + '(?:(?:[A-Za-z_][\\w.]*(?:Error|Exception)|Error|invalid_media): )*)'
    + '([^"\\n<>/\\\\]{1,200}?)(\\.' + MEDIA_EXT + ')(?= (?:has no (?:video|audio) stream|contains no frames|is not an? (?:image|video|audio) file)\\b)', 'gim');
// The upload's refusal of a file type (web/media_upload.js; long_paths.MEDIA_REFUSED).
const MEDIA_REFUSED = new RegExp(String.raw`(FreeVideo (?:cannot use \\?"|kann „|no puede usar (?:\\?"|“)|ne peut pas utiliser «\s?|non può usare “|nie może użyć pliku „|tidak dapat menggunakan “|`
    + String.raw`не может использовать «|не може використати «|“)|O FreeVideo não pode usar (?:\\?"|“)|无法使用“|無法使用「)([^\n]{1,300}?)`
    + String.raw`(?=(?:\\?"|”): (?:this file type|este tipo)|“ nicht verwenden|\s?»\s?: ce type|”: (?:questo tipo|jenis|ten typ)|»: (?:этот|цей) тип|` + '”'
    + String.raw` dosyasını|”：不支持|」：不支援)`, 'g');
// A file under folders (a/b.mp4): the folders are the person's too. One run of path characters at a time, so a long
// unbroken blob costs no more than its length (long_paths.PATH_TOKEN).
const PATH_TOKEN = /[^\s"`<>:|*?\[\]{},;=]+/g;
const LAST_MEDIA = new RegExp('^.*\\.' + MEDIA_EXT + '(?![\\p{L}\\p{N}_-])', 'iu');
// Where an absolute or ./ path begins: what follows it on its line may be the rest of it (long_paths.PATH_START).
const PATH_START = /(?<![^\s"'`(=:\[])(?:[\\/](?![\s/])|\.{1,2}[\\/])|(?<![A-Za-z])[A-Za-z]:[\\/]|\\\\|<PATH/g;
// Whether the last part of a path is a name with an extension. Read from the end: as one pattern it took the square of a long folder name.
const namedFileInFolder = path => {
    const slash = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\')), dot = path.lastIndexOf('.');
    return slash >= 0 && dot > slash && /^\w+$/.test(path.slice(dot + 1)) && /[^.]/.test(path.slice(slash + 1, dot));
};
// Whether such a path begins between the last line break or quote before a place and that place. For places asked in
// rising order: the text is read once, where a fresh search per place took the square of a line with many paths.
const pathBefore = text => {
    const breaks = text.matchAll(/[\n"]/g);
    let upcoming = breaks.next().value, start = 0, found, end = 0;
    return at => {
        while (upcoming && upcoming.index < at) { start = upcoming.index + 1; upcoming = breaks.next().value; }
        if (found === undefined || (found && found.index < start)) {
            PATH_START.lastIndex = start;
            found = PATH_START.exec(text);
            end = PATH_START.lastIndex;
        }
        return found !== null && end <= at;
    };
};
const relativeMedia = begunBefore => (all, offset, text) => {
    const token = all.replace(/^[(']+/, ''), lead = all.slice(0, all.length - token.length);
    if (!/[\\/]/.test(token) || /^(?:[\\/]|\.{1,2}[\\/])/.test(token) || text[offset - 1] === '>') return all;
    const found = LAST_MEDIA.exec(token)?.[0];
    if (!found || !namedFileInFolder(found)) return all;
    if (begunBefore(offset)) return all;
    return lead + wholeName(found) + token.slice(found.length);
};
const wholeName = name => {
    const base = name.split(/[\\/]/).pop(), dot = base.lastIndexOf('.');
    const shown = mediaName(base.slice(0, dot), base.slice(dot));
    return base !== name && shown === base ? '<PATH>/' + base : shown;
};
// Before the rules for paths, which would take the slash of "婚礼/a.png" and leave the folder's name.
const removeMediaReferences = text => {
    for (const pattern of [MEDIA_AFTER_SENTENCE, MEDIA_CANNOT_READ, MEDIA_BEFORE_SENTENCE])
        text = text.replace(pattern, (_, lead, stem, ext) => lead + wholeName(stem + ext));
    text = text.replace(MEDIA_REFUSED, (_, lead, name) => lead + '<FILE>' + (/\.[A-Za-z0-9]{1,10}$/.exec(name)?.[0] ?? ''));
    for (const pattern of QUOTED_MEDIA_NAMES)
        text = text.replace(pattern, (all, open, stem, ext, close) => {
            const name = stem + ext;
            // The rules for paths end one at a quote mark, so one inside a quoted path would leave the rest of a name.
            if (open.startsWith("'") && name.includes("'") && /^(?:[\\/]|[A-Za-z]:[\\/]|\.{1,2}[\\/])/.test(name))
                return open + '<PATH REMOVED>' + close;
            return !/[\\/]/.test(name) || /^(?:[\\/<]|[A-Za-z][\w+.-]*:|\.{1,2}[\\/])/.test(name) ? all : open + wholeName(name) + close;
        });
    return text.replace(PATH_TOKEN, relativeMedia(pathBefore(text)));
};
// The same symbols and emoji as SYMBOL_CHARS in freevideo_engine/long_paths.py.
const NAME_CHARS = '\\p{L}\\p{N}\\p{M}\\u00a9\\u00ae\\u200d\\u203c\\u2049\\u2122\\u2139\\u2190-\\u2bff\\u3030\\u303d\\u3297\\u3299\\ufe0f\\u{1f000}-\\u{1faff}_';
// The second branch takes the rest of a run that holds no name, so that no later place in it is tried again: the time
// stays in step with the length. Any name found from a later place would have been found from the first.
const BARE_MEDIA_NAME = new RegExp('(?<![' + NAME_CHARS + '<>/\\\\.@-])(?:([' + NAME_CHARS + '%+~,-][' + NAME_CHARS + '%+~,.()-]*(?: \\([^()\\n]{1,40}\\))?)(\\.' + MEDIA_EXT + ')(?![' + NAME_CHARS + '-])|[' + NAME_CHARS + '%+~,-][' + NAME_CHARS + '%+~,.()-]*)', 'giu');
const removeBareNames = text => text.replace(BARE_MEDIA_NAME, (run, stem, ext) => ext ? mediaName(stem, ext) : run);
const removeMediaNames = text => removeBareNames(QUOTED_MEDIA_NAMES.reduce(
    (done, pattern) => done.replace(pattern, (_, open, stem, ext, close) => open + mediaName(stem, ext) + close),
    removeFileLists(removeMediaReferences(text)).replace(INVALID_MEDIA_FILE, '$1<FILE>')));
const windowsPath = path => /^(?:[A-Za-z]:[\\/]|\\\\)/.test(path);
// A traceback's source file in a path: its name ends a path (keeping "<PATH>/setup.py") when a line number, a quote
// or the end of the line follows it, and the line goes on after it. A folder such as "node.js projects" is no source.
const SOURCE_NAME = /[\\/][A-Za-z0-9_.-]+\.(?:py|js|ts|mjs)(?=:\d|["'<>|]|$)/gm;
// Every local path in one piece of text that holds at most one source file name, at its end.
const removePathsIn = text => text.replace(LOCAL_PATH, (_, prefix, path, offset) => {
    if (/^\.\/(?:setup\.sh|test\.sh|freevideo)$/.test(path)) return prefix + path;
    // The engine may have redacted the text already: what follows its own <PATH> marker stays when it is one name,
    // and goes when it is the rest of a path (a user name with a space, a share).
    if (prefix === '>' && offset >= 5 && text.startsWith('<PATH>', offset - 5) && !/[\\/]/.test(path.slice(1))) return prefix + path;
    // The piece was cut right after a source file name: the path ends with it.
    const source = path.match(/[\\/]([A-Za-z0-9_.-]+\.(?:py|js|ts|mjs))$/);
    return prefix + (source ? '<PATH>/' + source[1] : pathRemoved(path, !windowsPath(path)));
});
// Every local path in text. The text is cut after each source file name and each piece read on its own, so a second
// path later on the line goes too ("<PATH>/a.py:12, see <PATH REMOVED>"), in one pass over the text.
const removePaths = text => {
    let out = '', start = 0;
    for (const found of text.matchAll(SOURCE_NAME)) {
        const end = found.index + found[0].length;
        out += removePathsIn(text.slice(start, end));
        start = end;
    }
    return out + removePathsIn(text.slice(start));
};
const AUTH_PARAM = String.raw`[\w-]+=(?:"[^"\r\n]*"|[^\s,"]*)`;
const AUTHORIZATION = new RegExp(String.raw`(\b(?:proxy-)?authori[sz]ation(?:\\?['"][ \t]*[:=,]|[ \t]*[:=])[ \t]*)`
    + String.raw`(?:(\\?['"])(?:(?!\2)[^\r\n])+`
    + String.raw`|((?:bearer|basic|digest|token|negotiate|ntlm|oauth|hawk|aws4-hmac-sha256|apikey|kerberos|mutual|scram-sha-\d+)[ \t]+)`
    + String.raw`(?:` + AUTH_PARAM + String.raw`(?:[ \t]*,[ \t]*` + AUTH_PARAM + String.raw`)*|[^\s,;'"]+)`
    + String.raw`|[^\r\n'"][^\r\n]*)`, 'gi');

// A short input (under 4 characters, such as "2" or "a") is removed as a whole word:
// not next to a letter, digit or underscore. A side that is itself a symbol ("@xy",
// "C++") has no such limit. An input with no letter or digit (spaces, ".", "-") says
// nothing and is not removed, or every dot of the report would go. An input of digits (and . or ,) only is also kept inside a decimal
// number ("2.00", "1,5"), so the engine's own figures stay readable.
function hideShortInput(text, secret) {
    const characters = Array.from(secret);
    const left = WORD_CHARACTER.test(characters[0]), right = WORD_CHARACTER.test(characters[characters.length - 1]);
    const digits = /^[0-9.,]*[0-9][0-9.,]*$/.test(secret);
    let result = '', from = 0, at;
    while ((at = text.indexOf(secret, from)) !== -1) {
        const end = at + secret.length;
        const before = Array.from(text.slice(Math.max(0, at - 2), at)), after = Array.from(text.slice(end, end + 2));
        const previous = before[before.length - 1] ?? '', next = after[0] ?? '';
        let keep = (left && WORD_CHARACTER.test(previous)) || (right && WORD_CHARACTER.test(next));
        if (!keep && digits)
            keep = (/^[.,]$/.test(previous) && /^[0-9]$/.test(before[before.length - 2] ?? ''))
                || (/^[.,]$/.test(next) && /^[0-9]$/.test(after[1] ?? ''));
        result += text.slice(from, at) + (keep ? secret : '<INPUT REMOVED>');
        from = end;
    }
    return result + text.slice(from);
}

// Both start a word only once, so a very long word takes time in step with its length, not with its square.
const JWT = /\beyJ[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b)?/g;
const NAMED_SECRET = /(["']?(?:(?<![\w-])[\w-]*(?:token|password|secret|credential|api[_-]?key)|cookie|username|hostname|computer_name)["']?\s*[:=]\s*)(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,;}]+)/gi;
// The steps a test holds against the patterns they replaced.
export const longTextSteps = {
    jwt: text => text.replace(JWT, (found, signed) => signed ? '<CREDENTIAL REMOVED>' : found),
    namedSecret: text => text.replace(NAMED_SECRET, '$1<REDACTED>'),
    fileLists: removeFileLists,
    bareNames: removeBareNames,
    namedFileInFolder,
    pathBefore,
};

// A fixed option standing in its own field is the program's word, not the user's: removed as an input, it would also
// go from the engine's sentences ("reference", "none"). The same word in any other field is removed like any other.
const isOption = (options, field, value) => Object.hasOwn(options, field) && options[field].includes(value);
const isNodeOption = (type, input, value) => Object.hasOwn(NODE_OPTIONS, type)
    && isOption(NODE_OPTIONS[type], input, Array.isArray(value) && value.length === 1 ? value[0] : value);

function reportRedactor(detail, context) {
    // Input values are used only to remove echoed private content. They are
    // never included in the report, nor are workflow/inputs/extra_info objects.
    const hidden = new Set(), seen = new WeakSet();
    // rows: the value is a Media node's list of files, so each row's own fields may hold one of its options.
    function remember(value, rows = false) {
        if (typeof value === 'string' && value) {
            hidden.add(value);
            hidden.add(JSON.stringify(value).slice(1, -1));
            hidden.add(value.replace(/\\/g, '\\\\').replace(/'/g, "\\'")
                .replace(/\r/g, '\\r').replace(/\n/g, '\\n').replace(/\t/g, '\\t'));
            for (const line of value.split(/\r?\n/)) if (line.trim()) hidden.add(line.trim());
            if (/^\s*[\[{]/.test(value)) {
                try { remember(JSON.parse(value), rows); } catch { /* ordinary prompt text */ }
            }
        } else if (value && typeof value === 'object' && !seen.has(value)) {
            seen.add(value);
            if (Array.isArray(value)) for (const item of value) remember(item, rows);
            else for (const [field, item] of Object.entries(value))
                if (!(rows && isOption(MEDIA_ROW_OPTIONS, field, item))) remember(item);
        }
    }
    const rememberInput = (type, input, value) => {
        if (!isNodeOption(type, input, value)) remember(value, type === 'FreeVideoMedia' && input === 'assets');
    };
    const rememberWidgets = node => {
        for (const widget of list(node?.widgets)) {
            // ComfyUI adds this control beside a seed, so its options are in the widget itself, not in our definitions.
            if (widget.name === 'control_after_generate' && list(widget.options?.values).includes(widget.value)) continue;
            rememberInput(scalar(node.comfyClass || node.type), widget.name, widget.value);
        }
    };
    for (const [input, value] of Object.entries(record(detail?.current_inputs)))
        rememberInput(scalar(detail.node_type), input, value);
    for (const row of Object.values(record(context.snapshot?.output)))
        for (const [name, input] of Object.entries(record(row?.inputs))) {
            // API links contain node IDs, not private input text.
            if (Array.isArray(input) && input.length === 2 && Number.isInteger(input[1])) continue;
            rememberInput(scalar(row.class_type), name, input);
        }
    for (const node of list(context.graph?._nodes)) {
        remember(node.properties?.freevideo_prompt_versions?.original);
        remember(node.properties?.freevideo_prompt_versions?.rewritten);
        remember(node.properties?.freevideo_prompt_versions?.model);
        rememberWidgets(node);
    }
    remember(context.node?.properties?.freevideo_prompt_versions?.original);
    remember(context.node?.properties?.freevideo_prompt_versions?.rewritten);
    remember(context.node?.properties?.freevideo_prompt_versions?.model);
    rememberWidgets(context.node);
    for (const node of Object.values(record(detail?.response?.node_errors ?? detail?.node_errors)))
        for (const reason of list(node?.errors))
            rememberInput(scalar(node?.class_type), reason?.extra_info?.input_name, reason?.extra_info?.received_value);
    const values = [...hidden].sort((a, b) => b.length - a.length);
    const removeInputs = value => {
        let text = scalar(value);
        for (const secret of values) {
            // Short values (under 4 characters) must not erase fragments of the
            // engine's own sentences or numbers ("2.00 GB"): see hideShortInput.
            if (secret.length >= 4 || NO_WORD_BOUNDARY.test(secret)) text = text.split(secret).join('<INPUT REMOVED>');
            else if (/[\p{L}\p{N}]/u.test(secret)) text = hideShortInput(text, secret);
        }
        return text;
    };
    // keepLoras: the text the failure card shows names the LoRA file; the report and its issue keep the reason, not the name.
    const redact = (value, {keepLoras = false} = {}) => {
        let text = removeInputs(value);
        if (!keepLoras) text = text.replace(/(\bThe LoRA \\*")[^\n]*?(\\*" is (?:not in your ComfyUI loras folders|not a \.safetensors file))/g, '$1<LoRA file>$2');
        // A local file written as a URL first (file:///C:/Users/..., file:/C:/..., file:C:/..., %-escaped): to the end of
        // its line like any path, spaces included, so no part of a user name is left after it.
        text = text.replace(FILE_URL, (_, prefix, path) => prefix + pathRemoved(path || '', !windowsPath(path || '')))
            .replace(/\b(?:https?|wss?|ftp|file):\/\/[^\s<>"']+/gi, '<URL REMOVED>')
            // Any authorization value, as long_paths.AUTHORIZATION reads it: after a known scheme only its
            // credentials (the reason after them stays), any other value to the end of its line or quote.
            .replace(AUTHORIZATION, '$1$2$3<CREDENTIAL REMOVED>')
            .replace(/\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+/gi, '<CREDENTIAL REMOVED>')
            .replace(/\b(?:hf_|sk-|gh[pousr]_|github_pat_)[A-Za-z0-9_-]{8,}\b/g, '<CREDENTIAL REMOVED>')
            .replace(JWT, (found, signed) => signed ? '<CREDENTIAL REMOVED>' : found)
            .replace(NAMED_SECRET, '$1<REDACTED>')
            .replace(/(["']?(?:prompt|negative_prompt|prompt_text|text)["']?\s*[:=]\s*)(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')/gi, '$1<INPUT REMOVED>')
            .replace(EMAIL, '<EMAIL REMOVED>')
            .replace(/\b(?:\d{1,3}\.){3}\d{1,3}\b/g, '<ADDRESS REMOVED>');
        // Keep traceback source basenames and line numbers, never drive names,
        // home directories or private media filenames (removePaths).
        // A path right after a colon ("Error:C:\\Users\\...", "error:/home/...") counts, not a URL's "://".
        if (!keepLoras) text = removeMediaReferences(text);
        text = removePaths(text);
        if (keepLoras) text = text.replace(FILE_REASON_WORD, '$1');
        if (!keepLoras) text = removeMediaNames(text);
        text = text.replace(/data:[^\s"'<>]+/gi, '<DATA REMOVED>');
        return text;
    };
    // Echoed input text only, for deciding what the error is about.
    redact.inputsOnly = removeInputs;
    return redact;
}

export function createErrorReport(detail, context = {}) {
    if (reports.has(detail)) return detail;
    if (captured.has(detail)) return captured.get(detail);
    const clean = reportRedactor(detail, context);
    const nodeIdentifier = value => /^\d+(?::\d+)*$/.test(scalar(value)) ? scalar(value) : clean(scalar(value));
    const response = record(detail?.response);
    const sourceNodes = record(response.node_errors ?? detail?.node_errors);
    const nodes = Object.entries(sourceNodes).map(([id, node]) => ({
        id: nodeIdentifier(id), type: clean(scalar(node?.class_type)),
        errors: list(node?.errors).map(reason => ({
            type: clean(scalar(reason?.type)), message: clean(scalar(reason?.message)),
            details: clean(scalar(reason?.details)), input: clean(scalar(reason?.extra_info?.input_name)),
        })),
    }));
    const stage = context.stage || (Object.keys(response).length ? 'submission' : 'execution');
    const nodeId = scalar(detail?.node_id) || (stage === 'submission' ? scalar(context.node?.id) : '');
    const graphNode = context.graph?.getNodeById?.(nodeId);
    const nodeType = scalar(detail?.node_type) || scalar(graphNode?.comfyClass || graphNode?.type);
    if (!nodes.length && nodeId) nodes.push({id: nodeIdentifier(nodeId), type: clean(nodeType), errors: []});
    const inputs = context.snapshot?.output?.[context.node?.id]?.inputs
        || (nodeType === 'FreeVideoGenerate' ? detail?.current_inputs : null);
    const settings = {};
    for (const key of ['width', 'height', 'seconds', 'seed', 'two_pass', 'base_steps', 'refine_steps']) {
        const value = Array.isArray(inputs?.[key]) && inputs[key].length === 1 ? inputs[key][0] : inputs?.[key];
        if (typeof value === 'boolean' || typeof value === 'number' && Number.isFinite(value)) settings[key] = value;
    }
    const cache = Array.isArray(inputs?.step_cache) && inputs.step_cache.length === 1 ? inputs.step_cache[0] : inputs?.step_cache;
    if (typeof cache === 'string' && (cache === 'none' || STEP_CACHES.includes(cache))) settings.step_cache = cache;
    const factor = Array.isArray(inputs?.upscale_factor) && inputs.upscale_factor.length === 1 ? inputs.upscale_factor[0] : inputs?.upscale_factor;
    if (typeof factor === 'string' && UPSCALE_FACTORS.map(String).includes(factor)) settings.upscale_factor = factor;
    const progress = {};
    for (const key of ['phase', 'stage']) if (typeof context.progress?.[key] === 'string') progress[key] = clean(context.progress[key]);
    for (const key of ['done', 'total']) if (Number.isFinite(context.progress?.[key])) progress[key] = context.progress[key];
    const message = scalar(response.error?.message) || scalar(response.error) || scalar(response.message)
        || scalar(detail?.exception_message) || scalar(detail?.message) || scalar(detail) || 'FreeVideo generation failed.';
    // The missing file's name is not kept: the report never holds typed or chosen input.
    const known = knownError(message) ?? (missingMedia(detail) === null ? null : 'media-missing');
    const kind = failureAdvice(errorText(detail), (en) => en, known).kind;
    const found = detectBrowserExtension(detail, {kind, known, scrub: clean.inputsOnly});
    // A script name the report would redact is not shown or saved either.
    const extension = found && {...found, script: found.script && clean(found.script) === found.script ? found.script : null};
    // The facts read right after a lost connection: only these keys, only flags, counts and fixed words.
    const connection = {};
    for (const [key, type] of [['online', 'boolean'], ['page_hidden', 'boolean'], ['secure_page', 'boolean'], ['engine_answers_after', 'boolean'],
        ['probe_timed_out', 'boolean'], ['http_status', 'number'], ['probe_ms', 'number']]) {
        const item = detail?.connection?.[key];
        if (typeof item === type && (type !== 'number' || Number.isFinite(item))) connection[key] = item;
    }
    if (['this-computer', 'local-network', 'other-address', 'host-name', 'unknown'].includes(detail?.connection?.page_address))
        connection.page_address = detail.connection.page_address;
    // The ComfyUI page's own version, kept only when it is a plain version number: FreeVideo ships one frontend, and a
    // request the page gives up on (a newer frontend stops waiting after a minute) reads differently on another.
    const frontendVersion = String(globalThis.__COMFYUI_FRONTEND_VERSION__ ?? '');
    const report = {
        schema: 'freevideo.error-report', schema_version: 1, created_at: new Date().toISOString(),
        stage, message: clean(message),
        ...(/^\d{1,3}(?:\.\d{1,4}){1,3}(?:[-+][0-9A-Za-z.]{1,20})?$/.test(frontendVersion) ? {frontend_version: frontendVersion} : {}),
        ...(Object.keys(connection).length ? {connection} : {}),
        // Chosen from the original message before redaction removes any input
        // text from it, so a card shown again from this report keeps its advice.
        known_error: known,
        browser_extension: extension,
        error_details: clean(scalar(response.error?.details) || scalar(detail?.details)),
        exception_type: clean(scalar(detail?.exception_type) || scalar(response.error?.type) || scalar(detail?.name)),
        http_status: Number.isInteger(detail?.status) ? detail.status : null,
        nodes, settings, progress, details: clean(errorText(detail)),
        privacy: {local_only: true, workflow_and_inputs_included: false,
            media_and_logs_included: false,
            redacted: ['known input text', 'absolute paths', 'URLs', 'email addresses', 'common credentials'],
            note: 'Review the report before sharing. It contains the reported error, not a full installation diagnostic bundle.'},
    };
    // What the card shows names a LoRA file; the report, its download and its issue carry the placeholder (not enumerable, so never serialized).
    Object.defineProperty(report, 'shown', {value: {message: clean(message, {keepLoras: true}),
        error_details: clean(scalar(response.error?.details) || scalar(detail?.details), {keepLoras: true}), details: clean(errorText(detail), {keepLoras: true})}});
    reports.add(report);
    const failedNode = graphNode || (String(context.node?.id) === nodeId ? context.node : null);
    const reportId = failedNode?.freevideoReportId || context.progress?.report_id;
    if (stage === 'execution' && nodeType === 'FreeVideoGenerate' && /^[a-f0-9]{32}$/.test(reportId || ''))
        diagnosticReports.add(report);
    if (detail && typeof detail === 'object') captured.set(detail, report);
    return report;
}

/** The plan failure's advice when the planner named what fits now. The failure dialog keeps only its first sentence (12-17: the line
    says what to do, the rest repeats it); a card without the line keeps the other advice as before. */
const PLAN_FITS = ['This computer can make {sizes} right now. Change the duration or resolution and generate again.',
    '现在可以生成：{sizes}。请调整时长或清晰度后重新生成。'];

// Failures of turning a reference video into depth (freevideo_engine/depth_reference.py), most specific first.
const RETRY_REPORT = ['Try again. Send us the report and we\'ll tune FreeVideo for your device.', '请重试。把报告发给我们，我们会针对你的设备专门优化。'];
// The engine's refusal of a preview with other first-pass steps (preview.validate_flags).
const PREVIEW_STEPS = [/A preview uses two-pass generation, which runs only with 8 first-pass steps/,
    'preview-steps', ['Preview first needs 8 first-pass steps', '先出预览需一采 8 步'], ['', ''],
    ['Set the first-pass steps to 8, or generate the full video instead of a preview, then generate again.', '请将一采步数改为 8，或不要只生成预览，再重新生成。']];
// A redo whose name was already used with other settings (chain_errors.py redo_request_changed): what happened and where
// to look first, instead of a plain "try again".
const REDO_CHANGED = [/This redo was already submitted with the earlier settings\./,
    'redo-request-changed', ['The redo did not start', '没有重新开始生成'],
    ['This redo was already submitted with the earlier settings.', '这次重新生成已按之前的设置提交过。'],
    ['Check the queue first. If you still want the current settings, choose "Redo from here" again.', '请先查看队列；仍需要按现在的设置生成时，再点一次“从这段重新生成”。']];
const REFERENCE_FAILURES = [
    [/Source video (?:frame count )?changed during depth (?:conversion|inspection)|reference video changed while it was being turned into lines/i,
        'reference-changed', ['The reference video changed', '参考视频在转换过程中被修改'],
        ['The reference video file changed while FreeVideo was converting it.', '转换参考视频的过程中，该文件已被修改。'],
        ['Try again, and leave the file unchanged until the video is generated.', '请重试，并在生成完成前保持该文件不变。']],
    [/Depth reference (?:needs a decodable video|video has no valid frame rate|video changes display rotation|video changes dimensions|video has no decodable frames)/i,
        'reference-unreadable', ['The reference video cannot be read', '无法读取参考视频'],
        ['FreeVideo could not read this reference video frame by frame.', 'FreeVideo 无法逐帧读取这段参考视频。'],
        ['Convert it to a standard MP4 with one fixed size, or choose another video, then try again.', '请把它转成尺寸固定的标准 MP4，或换一段视频，然后重试。']],
    [/Depth reference weights are unavailable|Depth reference weight size\/SHA-256 verification failed/i,
        'reference-model', ['The depth model could not be downloaded', '深度模型未能下载'],
        ['Depth only uses a small model, which could not be downloaded or verified.', '“仅参考深度”需要一个小模型，这次未能下载或校验未通过。'],
        ['Check the network connection or choose another download source in Settings, then try again.', '请检查网络，或在设置里换一个下载源，然后重试。']],
    [/Not enough free GPU memory for depth reference/i,
        'reference-vram', ['Not enough GPU memory for depth', '显存不足，无法提取深度'],
        ['Extracting depth needs free GPU memory, and other programs were using it.', '提取深度需要空闲显存，当时被其他程序占用。'],
        ['Try again.', '请重试。']],
    [/Depth reference needs 1 GiB working RAM|Depth reference stopped to preserve 1 GiB|Turning the reference video into lines stopped to keep 1 GiB/i,
        'reference-ram', ['Not enough memory to convert the reference video', '内存不足，参考视频未能转换完成'],
        ['FreeVideo stopped converting the reference video to keep the computer responsive.', '为保证电脑正常运行，FreeVideo 停止了参考视频的转换。'],
        ['Try again.', '请重试。']],
    [/Not enough disk space to stage (?:depth|line) frames/i,
        'reference-disk', ['Not enough disk space', '磁盘空间不足'],
        ['Converting the reference video needs temporary space on the drive that holds FreeVideo\'s data.', '转换参考视频需要在 FreeVideo 数据所在的磁盘上临时占用一些空间。'],
        ['Free some space on that drive, then try again.', '请在该磁盘上腾出一些空间，然后重试。']],
    [/CUDA is unavailable for depth reference/i,
        'reference-gpu', ['The GPU is not available for depth', '暂时无法用显卡提取深度'],
        // Raised when the depth step starts on a computer set up for the GPU, but the graphics driver offers none to it.
        ['When depth extraction started, the graphics driver did not make the GPU available.', '开始提取深度时，显卡驱动未提供可用的显卡。'],
        ['Restart FreeVideo and try again. Send us the report and we\'ll tune FreeVideo for your device.', '请重启 FreeVideo 后重试。把报告发给我们，我们会针对你的设备专门优化。']],
    [/(?:Depth|Line) reference worker exited with|Depth reference worker exited with code|Depth reference cache unexpectedly contains|Depth reference output dimensions|Depth model returned invalid|Depth reference device must be/i,
        'reference-failed', ['The reference video could not be converted', '参考视频未能转换'],
        ['Converting the reference video stopped unexpectedly.', '参考视频转换时意外中止。'], RETRY_REPORT],
];

// The disk card's errors; a model download that found no room (model_manifest.repair) is one.
const DISK_FULL = /No space left on device|WinError 112|(?<!Host is down \()os error 112\b|not enough space on the disk|磁盘空间不足|disk (?:is )?full|Not enough disk space to download them again/i;

// Match explicit failure signatures, not a guessed GPU/RAM capacity. Keep the
// original error separately so an explanation never replaces diagnostic data.
// known: a report's known_error. Pass null when the report has none, so an
// echoed sentence in its redacted text is not taken for the engine's message.
export function failureAdvice(value, t, known = knownError(value)) {
    // What each download source returned never changes which advice applies.
    const text = String(value).slice(0, 65536).replace(/\nSources tried(?: for [^\n:]{1,80})?:\n(?:  - [^\n]*(?:\n|$))*/g, '\n');
    const row = (kind, title, summary, action) => ({kind, title: t(...title), summary: t(...summary), action: t(...action)});
    if (known?.kind === 'sampling-table') {
        // Names and plan matching follow sampling_effort.js; metadata carries no user text.
        const levels = SAMPLING_EFFORTS.map(tier => [tier.name, tier.zh]);
        const level = tableLevel(known.base_steps, known.two_pass, known.refine_steps, known.step_cache ?? null, known.scale ?? 2);
        const index = SAMPLING_EFFORTS.findIndex(tier => tier.name === level?.name);
        const custom = index < 0;
        // Tables follow the step count: a level with the same steps and passes (Light and Medium) needs the same download.
        const available = known.available.filter(i => SAMPLING_EFFORTS[i]?.steps !== known.base_steps || SAMPLING_EFFORTS[i].twoPass !== known.two_pass);
        // A level's name stays on one line: the quoted name is held where the page shows it (i18n.js holdNames).
        const also = available.map((i, at) => at === available.length - 1 ? t('{level}', '“{level}”档', { level: t(...levels[i]) }) : t('{level}', '“{level}”', { level: t(...levels[i]) }));
        const list = also.length < 2 ? also[0] || '' : also.slice(0, -1).join(t(', ', '、')) + t(' or ', '或') + also.at(-1);
        const bytes = known.missing_bytes;
        // As launcher_copy.size_text: one decimal for GB, whole MB; decimal units on macOS.
        let size = bytes >= 2**30 ? (bytes / 2**30).toFixed(1) + ' GB' : Math.floor(bytes / 2**20) + ' MB';
        if (known.decimal_sizes) {
            const unit = [[1e12, 'TB', 2], [1e9, 'GB', 2], [1e6, 'MB', 1]].find(([scale]) => bytes >= scale);
            size = unit ? Number((bytes / unit[0]).toFixed(unit[2])) + ' ' + unit[1] : Math.round(bytes / 1e3) + ' KB';
        }
        // An upscale of a finished video is no quality level, and no other level would do instead.
        if (known.upscale) return {...row('sampling-table', ['The files for upscaling are not downloaded yet', '放大所需的文件尚未下载'], ['', ''], ['', '']),
            summary: t('The first upscale needs a download (about {size}) that did not finish this time. Check the network connection, then upscale again.', '第一次放大要先下载（约 {size}），这次未能下载完成。请检查网络后再放大一次。', { size }), plain: true};
        // References with no level to go on with: the card says what the files are for.
        if (known.references === 'audio') return {...row('sampling-table', ['The files for reference audio are not downloaded yet', '参考音频所需的文件尚未下载'], ['', ''], ['', '']),
            summary: t('Reference audio needs a download (about {size}) that did not finish this time. Check the network connection, then generate again.', '使用参考音频要先下载（约 {size}），这次未能下载完成。请检查网络后再生成一次。', { size }), plain: true};
        if (known.references === 'images') return {...row('sampling-table', ['The files for reference images are not downloaded yet', '参考图所需的文件尚未下载'], ['', ''], ['', '']),
            summary: t('Reference images need a download (about {size}) that did not finish this time. Check the network connection, then generate again.', '使用参考图要先下载（约 {size}），这次未能下载完成。请检查网络后再生成一次。', { size }), plain: true};
        // A custom step count is not a quality level: no "档" / "quality level" for it.
        const title = custom
            ? ['Custom ({steps} steps) is not downloaded yet', '“自定义（{steps} 步）”尚未下载', { steps: known.base_steps }]
            : ['The {level} quality level is not downloaded yet', '“{level}”档尚未下载', { level: t(...levels[index]) }];
        const summary = custom
            ? t('This step count needs a download (about {size}) that did not finish this time. Generate again when online and it downloads automatically.', '这个步数要先下载（约 {size}），这次未能下载完成。联网后再生成一次，会自动下载。', { size })
            : t('This level needs a download (about {size}) that did not finish this time. Generate again when online and it downloads automatically.', '这一档要先下载（约 {size}），这次未能下载完成。联网后再生成一次，会自动下载。', { size });
        return {...row('sampling-table', title, ['', ''], ['', '']), summary: summary + (available.length ? t(' You can also use {levels} for now.', '也可以先用{levels}。', { levels: list }) : ''), plain: true};
    }
    // ComfyUI and worker tracebacks carry English exceptions. Translate these
    // actionable failures through the existing signature/advice path.
    for (const {key, title, summary} of PLAIN_ERRORS) {
        if (key !== known) continue;
        // A video this FreeVideo's own task kept waiting: the card says which task (busy_tasks.js).
        const own = key === 'engine-busy' ? ownBusyTask(text) : null;
        if (own) return {...row(key, title, summary, ['', '']), plain: true,
            summary: t('FreeVideo is {task}. Try again when it finishes.', 'FreeVideo 正在{task}，请在完成后重试。', { task: t(...BUSY_TASKS[own]) })};
        return {...row(key, title, summary, ['', '']), plain: true};
    }
    // A reference video turned into depth (depth_reference.py) failed: the cause in people's words and the
    // next step, in both languages; the engine's own sentence stays in the details below.
    for (const [pattern, kind, title, summary, action] of [...REFERENCE_FAILURES, PREVIEW_STEPS, REDO_CHANGED]) {
        if (pattern.test(text)) return row(kind, title, summary, action);
    }
    if (known === 'media-missing')
        return {...row('media-missing', ['A media file is missing', '找不到素材'],
            ['Upload or select the missing media file again, then generate.', '请重新上传或选择缺少的素材后再生成。'], ['', '']), plain: true};
    if (/Prompt outputs failed validation|Required input is missing|Value not in list|Return type mismatch|Failed to validate prompt|value (?:\S+ )?(?:smaller|bigger) than/i.test(text))
        return row('validation', ['Check generation settings', '检查生成设置'],
            ['The generation settings did not pass validation; see the error details below.', '生成设置未通过检查，可查看下方错误详情。'],
            ['Check the named inputs, connections and model choices. Copy the details or export the error report when asking for help.', '检查下方指出的输入、节点连接和模型选项；反馈时可复制详情或导出错误报告。']);
    if (/FreeVideo resource planning could not admit/i.test(text)) {
        // The planner names smaller requests it admitted on this GPU just now.
        const fits = [...(/Fits now: ([^\n]+?)\.?(?:\n|$)/.exec(text)?.[1] || '').matchAll(/(\d+)x(\d+) (up to|at) ([\d.]+) s/g)]
            .map(([, width, height, kind, seconds]) => ({width, height, longest: kind === 'up to', seconds: Number(seconds)}));
        if (fits.length) {
            const sizes = fits.map(f => {
                const values = { size: `${f.width}\u00a0×\u00a0${f.height}`, seconds: f.seconds.toFixed(1) };
                return f.longest ? t('{size} up to {seconds}\u00a0s', '{size} 最长 {seconds}\u00a0秒', values) : t('{size} at {seconds}\u00a0s', '{size} 生成 {seconds}\u00a0秒', values);
            }).join(t(', or ', '，或 '));
            // The planner's own words say which memory refused it.
            if (/could not admit this request: RAM\s*(?:\n|$)/.test(text))
                return row('resources', ['Not enough memory', '内存不足'],
                    ['Generation did not start because there is not enough available memory.', '可用内存不足，本次生成未开始。'],
                    [...PLAN_FITS, { sizes }]);
            return row('resources', ['Not enough GPU memory', '显存不足'],
                ['Generation needs more GPU memory than is currently available.', '生成所需显存超过当前可用量。'],
                [...PLAN_FITS, { sizes }]);
        }
        // An amount of Reserved VRAM someone set, which alone keeps the request out (policy.ResourceError): freeing memory cannot help.
        const kept = /could not admit this request: GPU\n[\s\S]*Reserved VRAM is set to ([\d.]+) GiB; with the automatic reserve/.exec(text);
        if (kept)
            return row('reserve-limit', ['Not enough GPU memory', '显存不足'],
                ['Reserved VRAM is set to {reserve}\u00a0GB, and what is left is not enough to start.',
                 '“预留显存”设为 {reserve}\u00a0GB，剩下的显存不够开始生成。', { reserve: Number(kept[1]) }],
                ['In Settings › Advanced, turn on Automatic optimization under Reserved VRAM and save, then retry.',
                 '在“设置 › 高级”的“预留显存”中打开“自动优化”并保存，再重试。']);
        // Nothing smaller fits: what to free, from the planner's own numbers. A smaller size would not help here.
        // A figure that only holds once Reserved VRAM is automatic is not said: other programs are not the cause.
        const short = /Free VRAM needed: about ([\d.]+) GiB; free now: ([\d.]+) GiB of ([\d.]+) GiB(?!\. Set Reserved VRAM)/.exec(text);
        if (short)
            return row('resources', ['Not enough GPU memory', '显存不足'],
                ['This GPU has {free}\u00a0GB of {total}\u00a0GB memory free. A generation needs about {needed}\u00a0GB to start.',
                 '这张显卡共 {total}\u00a0GB 显存，当前空闲 {free}\u00a0GB，开始生成需要约 {needed}\u00a0GB。', { needed: short[1], free: short[2], total: short[3] }],
                ['Other programs are using the GPU memory.', '显存正被其他程序占用。']);
        if (/could not admit this request: RAM\s*(?:\n|$)/.test(text))
            return row('resources', ['Not enough memory', '内存不足'],
                ['Generation did not start because there is not enough available memory.', '可用内存不足，本次生成未开始。'],
                ['Lower the resolution or duration, then retry.', '可调低分辨率或缩短时长后重试。']);
        // It needs more than the card has in all (policy.describe_free_vram): freeing memory cannot help.
        const over = /This request needs a GPU with about ([\d.]+) GiB of free VRAM; this one has ([\d.]+) GiB in all/.exec(text);
        if (over)
            return row('card-limit', ['Not enough GPU memory', '显存不足'],
                ['These settings need about {needed}\u00a0GB of free GPU memory; this GPU has {total}\u00a0GB in all.',
                 '这组设置需要约 {needed}\u00a0GB 空闲显存，这张显卡共 {total}\u00a0GB。', { needed: over[1], total: over[2] }],
                ['Choose a lower resolution or a shorter duration and retry.', '请降低分辨率或缩短时长后重试。']);
        return row('resources', ['The request exceeds available memory', '当前任务的可用内存不足'],
            ['Generation did not start because there is not enough available RAM or GPU memory.', '可用内存或显存不足，本次生成未开始。'],
            ['Lower the resolution or duration, then retry.', '可调低分辨率或缩短时长后重试。']);
    }
    // A run that took memory from other programs and was stopped because paging kept slowing it (paging_guard.py): the
    // memory card. This page cannot change the size, so it does not offer the size that fits now as a key (the 0.7
    // page's card does, app/src/failure/advice.ts fitsCard); the sizes stay in the details.
    if (/FreeVideo stopped this request: it ran by paging other programs' memory out/.test(text))
        return row('ram', ['System memory headroom is too low', '系统可用内存不足'],
            ['Generation stopped because available memory was too low.', '可用内存不足，生成已停止。'],
            RETRY_REPORT);
    if (/commit headroom exhausted|paging file is too small|页面文件太小|WinError 1455|os error 1455|DefaultCPUAllocator: not enough memory/i.test(text))
        return row('commit', ['Not enough Windows memory', 'Windows 内存不足'],
            ['Windows cannot provide enough memory for generation right now.', 'Windows 暂时无法提供生成所需的内存。'],
            ['To make the paging file larger: search the Start menu for “Advanced system settings”, open Performance › Settings › Advanced › Virtual memory › Change, choose “System managed size”, then restart the computer.',
                '如需调大分页文件：在开始菜单搜索“高级系统设置”，依次打开“性能”的“设置”、“高级”、“虚拟内存”的“更改”，选“系统管理的大小”，然后重启电脑。']);
    // Refused before it starts: more than this Mac can allocate at all, so closing
    // other applications cannot help (macos_generate.request_admission).
    if (/needs at least [\d.]+ GiB of unified memory for .*this Mac can allocate at most/i.test(text))
        return row('unified-memory-limit', ['Not enough unified memory', '统一内存不足'],
            ['These settings need more memory than the device can provide.', '这组设置需要的内存超过设备上限。'],
            ['Choose a lower resolution or a shorter duration and retry.', '请降低分辨率或缩短时长后重试。']);
    // The start-of-request check does not depend on the settings, so lowering them is no advice here.
    if (/Native generation needs at least .* unified memory/i.test(text)) {
        // The engine states what it saw ("2.2 GB of 8.0 GB is available and 4.0 GB is required"); an older report has no numbers.
        const seen = /(\d+(?:\.\d)?) GiB of (\d+(?:\.\d)?) GiB is available and (\d+(?:\.\d)?) GiB is required/.exec(text);
        return row('unified-memory', ['Not enough unified memory', '统一内存不足'],
            seen ? ['This Mac has {free}\u00a0GB of {total}\u00a0GB memory available. A generation needs at least {needed}\u00a0GB to start.',
                    '这台 Mac 共 {total}\u00a0GB 内存，当前可用 {free}\u00a0GB，开始生成至少需要 {needed}\u00a0GB。', { free: seen[1], total: seen[2], needed: seen[3] }]
                : ['This Mac does not have enough free memory right now to start this generation.', '这台 Mac 当前可用的内存不足以开始这次生成。'],
            ['Try again.', '请重试。']);
    }
    // A pass that memory stopped (macos_generate): which one, about how much more it needed, and what the engine reckoned
    // smaller by the memory there was then.
    const stopped = /MPS generation reached the unified-memory limit in the (first|second) pass(?:: about ([\d.]+) GiB more was needed)?/.exec(text);
    if (stopped) {
        const first = stopped[1] === 'first', more = { gb: Number(stopped[2]).toFixed(1) };
        const fits = [...(/Fits now: ([^\n]+?)\.?(?:\n|$)/.exec(text)?.[1] || '').matchAll(/(\d+)x(\d+) (up to|at) ([\d.]+) s/g)].map(found => ({longest: found[3] === 'up to'})), size = fits.some(f => !f.longest), length = fits.some(f => f.longest);
        return row('unified-memory', ['Generation did not finish: not enough memory', '内存不足，这次未能生成'],
            stopped[2] ? first ? ['The first pass needed about {gb}\u00a0GB more memory than was available.', '一采需要的内存比当时可用的多约 {gb}\u00a0GB。', more]
                    : ['The second pass needed about {gb}\u00a0GB more memory than was available.', '二采需要的内存比当时可用的多约 {gb}\u00a0GB。', more]
                : first ? ['The first pass needed more memory than was available.', '一采需要的内存超过当时可用量。']
                    : ['The second pass needed more memory than was available.', '二采需要的内存超过当时可用量。'],
            size && length ? ['It can be made at a smaller size or shorter; everything else stays the same. Send us the report and we\'ll tune FreeVideo for your device.',
                    '可以换小一档尺寸，或缩短时长，其他设置不变。把报告发给我们，我们会针对你的设备专门优化。']
                : size ? ['It can be made at a smaller size; everything else stays the same. Send us the report and we\'ll tune FreeVideo for your device.',
                    '可以换小一档尺寸，其他设置不变。把报告发给我们，我们会针对你的设备专门优化。']
                : length ? ['It can be made shorter; everything else stays the same. Send us the report and we\'ll tune FreeVideo for your device.',
                    '可以缩短时长，其他设置不变。把报告发给我们，我们会针对你的设备专门优化。']
                : ['Lower the resolution or duration, then retry. Send us the report and we\'ll tune FreeVideo for your device.', '可调低分辨率或缩短时长后重试。把报告发给我们，我们会针对你的设备专门优化。']);
    }
    if (/MPS backend out of memory|MPS (?:generation|encoding|decoding) reached|No unified-memory allowance/i.test(text))
        return row('unified-memory', ['Not enough unified memory', '统一内存不足'],
            ['Generation needed more memory than was available.', '生成所需内存超过当时可用量。'],
            ['Lower the resolution or duration, then retry. Send us the report and we\'ll tune FreeVideo for your device.', '可调低分辨率或缩短时长后重试。把报告发给我们，我们会针对你的设备专门优化。']);
    if (/CUDA out of memory|torch\.OutOfMemoryError|cudaErrorMemoryAllocation/i.test(text))
        return row('vram', ['GPU memory unavailable', '显存暂不可用'],
            ['', ''],
            ['Try again.', '请重试。']);
    const ramReasons = /RAM guard:\s*([a-z_, ]+)/i.exec(text)?.[1] || '';
    if (ramReasons.includes('system_or_commit_pressure') && !ramReasons.includes('working_memory_budget'))
        return row('ram', ['System memory headroom is too low', '系统可用内存不足'],
            ['Generation stopped because available memory was too low.', '可用内存不足，生成已停止。'],
            RETRY_REPORT);
    // The memory limit someone set was crossed (the engine enforces it only when it was set, system.inference_pressure),
    // also when memory was low too: raising the limit is the fix, so the card is not one of the memory cards that offer
    // a clean up. The limit is the one set for FreeVideo at setup or on its command
    // line, not a setting in the app; the Performance slider's budget is an estimate the guard does not enforce.
    if (ramReasons.includes('working_memory_budget'))
        return row('memory-limit', ['Memory limit reached', '已达到内存上限'],
            ['This generation needs more memory than the limit set for FreeVideo.', '这次生成需要的内存超过了为 FreeVideo 设定的上限。'],
            RETRY_REPORT);
    if (/RAM guard:|crossed its RAM budget|Insufficient currently available memory|DefaultCPUAllocator: can't allocate memory/i.test(text))
        return row('ram', ['Memory is low or its limit was reached', '内存不足或已达到上限'],
            ['Generation stopped because memory was low or its configured limit was reached.', '内存不足或已达到设置的上限，生成已停止。'],
            RETRY_REPORT);
    // The engine's own folder cannot be read (paths.py INSTALL_UNREADABLE). Its trace says PermissionError, so this
    // stands before the output-folder card. (The 0.7 page first asks to repair a folder Windows refuses, with keys this
    // page does not have: here it stays this card, app/src/failure/parity.test.ts names the difference.)
    if (/INSTALL_FOLDER_UNREADABLE:/.test(text))
        return row('dependencies', ['A runtime component could not load', '运行组件无法加载'],
            ['A component needed to run FreeVideo could not load.', 'FreeVideo 所需的运行组件未能加载。'],
            repairAction());
    if (outputNotWritable(text))
        return row('output-folder', ['The output folder cannot be written to', '输出目录不可写'],
            ['The video could not be saved.', '视频未能保存。'],
            ['Check that the output folder can be written to, then retry.', '请检查输出文件夹的写入权限后重试。']);
    // The prepared model's missing files were downloaded again before the run and that did not finish (model_manifest.repair):
    // Retry runs the download and the generation again. Lack of room is the disk card's (below).
    if (/MODEL_FILES_MISSING:/.test(text) && !DISK_FULL.test(text))
        return row('model-files-incomplete', ['Model files could not be completed', '模型文件未能补齐'],
            ['FreeVideo tried to download the missing model files again but did not finish.', 'FreeVideo 已自动重新下载缺失的模型文件，但没有完成。'],
            ['Check the network connection, then try again.', '请检查网络连接后重试。']);
    if (/ENCODER_MODEL_MISSING:|MODEL_MANIFEST_MISSING:|Model in folder ['"]text_encoders['"] with filename ['"][^\r\n]+?['"] not found\./i.test(text)
            || /manifest\.json/i.test(text) && /No such file|FileNotFoundError|\[Errno 2\]/i.test(text))
        return row('model-files', ['The model is not fully installed', '模型未安装完整'],
            ['Some of the model files FreeVideo needs are missing.', 'FreeVideo 需要的部分模型文件缺失。'],
            repairAction());
    if (modelTableDamaged(text))
        return row('model-files', ['The model is not fully installed', '模型未安装完整'],
            ['Some of the model files FreeVideo needs are missing or damaged.', 'FreeVideo 需要的部分模型文件缺失或已损坏。'],
            repairAction());
    // The second form is the tokenizers library's own error when its vocab or merges file is gone.
    if (/FreeVideo text encoder files are missing|`vocab` and `merges` must be both be from memory/i.test(text))
        return row('encoder-files', ['The model is not fully installed', '模型未安装完整'],
            ['Some of the model files FreeVideo needs are missing.', 'FreeVideo 需要的部分模型文件缺失。'],
            repairAction());
    // Upscaling by the small frame-wise model (frame_upscale.py: 4K or the quick size): its download, disk need and GPU memory.
    // Older versions said "4K" in these sentences.
    if (/The (?:4K )?upscale model (?:could not be downloaded|failed its size\/SHA-256 check)/.test(text))
        return row('upscale-download', ['The upscale model could not be downloaded', '放大模型未能下载'],
            ['Upscaling uses a small model (about 5 MB), which could not be downloaded or verified this time.', '放大要用一个约 5 MB 的小模型，这次未能下载，或下载后校验未通过。'],
            ['Check the network connection or choose another download source in Settings, then try again. Send us the report and we\'ll tune FreeVideo for your device.',
             '请检查网络，或在设置里换一个下载源，然后重试。把报告发给我们，我们会针对你的设备专门优化。']);
    // A video the upscale refuses (frame_upscale.REASONS): the engine's own code picks the cause and the next step.
    const refused = /Cannot upscale this video \((outside|missing|no_request|unfinished|preview|streams|size_step|size_4k)\)/.exec(text)?.[1];
    if (refused) {
        const why = {
            outside: ['It is not in the FreeVideo output folder.', '它不在 FreeVideo 的输出文件夹里。'],
            missing: ['The video file is missing or cannot be read.', '找不到这个视频文件，或文件无法读取。'],
            no_request: ['A merged or imported video can only be upscaled to the largest size.', '合并或导入的视频只能放大到最大尺寸。'],
            unfinished: ['Its generation did not finish.', '它未能生成完成。'],
            preview: ['It is a preview.', '它是预览视频。'],
            streams: ["This video's format cannot be upscaled.", '这个视频的格式不能放大。'],
            size_step: ['Its size can only be upscaled to the largest size.', '它的尺寸只能放大到最大尺寸。'],
            size_4k: ['It is already the largest size.', '它已经是最大的尺寸。']}[refused];
        const next = {
            outside: ['Choose a video from Creations.', '请从作品库里选择视频。'],
            missing: ['It may have been moved or deleted. Choose another video from Creations.', '它可能已被移动或删除，请从作品库里另选一个视频。'],
            no_request: ['Choose the row with the largest size under Upscale, or upscale each clip before merging.', '请在放大的几项里选尺寸最大的一项，或先放大各个片段再合并。'],
            unfinished: ['Choose a finished video from Creations.', '请从作品库里选择已完成的视频。'],
            preview: ['Generate the full video first, then upscale it.', '请先生成完整视频，再放大。'],
            streams: ['Choose a video generated by FreeVideo.', '请选择 FreeVideo 生成的视频。'],
            size_step: ['Choose the row with the largest size under Upscale.', '请在放大的几项里选尺寸最大的一项。'],
            size_4k: ['', '']}[refused];
        return row('upscale-refused', ['This video cannot be upscaled', '这个视频不能放大'], why, next);
    }
    if (/Not enough disk space to save the (?:4K|upscaled) video/.test(text)) {
        const megabytes = /about (\d+) MB is needed/.exec(text)?.[1];
        return row('upscale-disk', ['Not enough disk space for the upscaled video', '磁盘空间不足，放大后的视频未能保存'],
            megabytes ? ['The upscaled video needs about {megabytes} MB on the drive of the output folder.', '放大后的视频需要输出文件夹所在磁盘约 {megabytes} MB 空间。', { megabytes }]
                : ['The upscaled video needs more space on the drive of the output folder.', '放大后的视频需要输出文件夹所在磁盘更多空间。'],
            ['Free some space on that drive, then try again.', '请在该磁盘上腾出空间后重试。']);
    }
    if (/Not enough GPU memory to upscale(?: to 4K)?\./.test(text))
        return row('upscale-memory', ['Not enough GPU memory to upscale', '显存不足，放大未能完成'],
            ['Upscaling needs about 1.5 GB of free GPU memory, and other programs were using it.', '放大需要约 1.5 GB 空闲显存，当时被其他程序占用。'],
            ['Try again.', '请重试。']);
    // freevideo_engine/finite_steps.py: the calculation gave values that are not numbers, on both kinds of kernels.
    if (/Sampling gave values that are not finite numbers|Non-finite (?:video\/audio|first-pass) latents|Latent upscaling requires finite|Latent upscaler produced nonfinite values/i.test(text))
        return row('not-finite', ['Generation did not finish', '生成未完成'],
            ['The graphics card did not produce a usable picture. If it is overclocked, set it back to its default speed and try again.', '显卡没有得出可用的画面。如果显卡已超频，请恢复默认频率后重试。'],
            ['Send us the report and we\'ll tune FreeVideo for your device.', '把报告发给我们，我们会针对你的设备专门优化。']);
    // freevideo_engine/decoded_pixels.py and macos_decode.py: the decoder returned values that are not numbers.
    if (/video decoder produced (?:invalid|nonfinite) pixels/i.test(text))
        return row('decode-pixels', ['The video could not be decoded', '视频未能解码'],
            ['Decoding produced invalid frames, so no video was saved.', '解码出的画面无效，本次没有保存视频。'],
            ['Try again. Send us the report and we\'ll tune FreeVideo for your device.', '请重试。把报告发给我们，我们会针对你的设备专门优化。']);
    if (DISK_FULL.test(text))
        return row('disk', ['Disk space is insufficient', '磁盘空间不足'],
            ['FreeVideo could not write a required file.', 'FreeVideo 无法写入所需文件。'],
            ['Free some space on the drives that hold FreeVideo and your creations, then try again.', '请在 FreeVideo 所在的磁盘和保存作品的磁盘上清理出空间，然后重试。']);
    // freevideo_engine/network.py PackageResolutionError: the versions do not fit this computer, not the download.
    if (/Required packages cannot be installed on this computer/.test(text)) {
        const names = /Required packages cannot be installed on this computer: ([^\r\n]+?)\.(?:\r?\n|$)/.exec(text);
        return row('package-resolution', ['No version of the required packages is available for this computer', '所需的软件包没有适用于这台电脑的版本'],
            names ? [names[1], names[1]] : ['', ''],
            ['Switching the download source or connection mode gives the same result. Send us the report and we\'ll tune FreeVideo for your device.',
             '更换下载源或连接方式后结果相同。把报告发给我们，我们会针对你的设备专门优化。']);
    }
    if (/Model download paused|unexpected-transfer-size|ConnectionError|ConnectTimeout|ReadTimeout|Every download source failed|All Git sources failed|All package sources failed|curl-28/i.test(text))
        return row('download', ['Download did not finish', '下载未完成'],
            ['A transfer failed or its received data did not match the expected file.', '传输中断，或收到的数据与预期文件不一致。'],
            ['Choose another download source in Settings and retry; download progress is kept.', '可在设置中切换下载源后重试，下载进度会保留。']);
    // Windows application control refused a file (the code is added by app_control.py in any system language).
    // Reinstalling changes nothing, so this stands before the Repair card; the words are the launcher's.
    if (/WinError 4551|Application Control policy has blocked/.test(text)) {
        const advice = row('app-control', ['Windows blocked some runtime files', 'Windows 拦截了运行组件'],
            ['Smart App Control in Windows blocked files that FreeVideo needs, so FreeVideo cannot run on this computer.',
             'Windows 的“智能应用控制”拦截了 FreeVideo 需要的文件，FreeVideo 无法在这台电脑上运行。'],
            ['Smart App Control cannot make an exception for one program. FreeVideo can run only if it is turned off: search Windows for "Smart App Control" and open its settings.',
             '智能应用控制不能为单个程序设置例外。只有关闭它，FreeVideo 才能运行：在 Windows 搜索中输入“智能应用控制”，打开它的设置。']);
        advice.action += '\n' + t("Turning it off lowers Windows' protection against unknown programs. On some versions of Windows, it can be turned on again only by resetting Windows.",
            '关闭后，Windows 对未知程序的防护会降低；在部分 Windows 版本上，关闭后只有重置 Windows 才能重新打开。');
        return advice;
    }
    // torchvision says this when its native library did not load: a missing or changed file, or a torchvision that
    // does not match the installed PyTorch. Repair compares the versions and puts the pinned files back.
    if (/ModuleNotFoundError|No module named|DLL load failed|operator torchvision::\w+ does not exist/i.test(text))
        return row('dependencies', ['A runtime component could not load', '运行组件无法加载'],
            ['A component needed to run FreeVideo could not load.', 'FreeVideo 所需的运行组件未能加载。'],
            ['Select "Repair" in the launcher under Settings > Environment. Send us the report and we\'ll tune FreeVideo for your device.', '可在启动器“设置 → 环境”里点“修复”。把报告发给我们，我们会针对你的设备专门优化。']);
    // Multi-GPU executors stopped: every one of them, or twice under the same task
    // (freevideo_engine/tasks/engine_pool.py NO_EXECUTOR, EXITED_AGAIN).
    if (/every GPU process has stopped|GPU process exited again while running this task/i.test(text))
        return row('executors', ['Generation stopped unexpectedly', '生成意外中断'],
            ['', ''],
            ['Restart FreeVideo and generate again.', '请重启 FreeVideo 后重新生成。']);
    // The generation process ended without a Python error: it crashed or was ended from outside. The code
    // names which (freevideo_engine/failure_details.py generation_failure prints "(exit N)"); the number stays in the details.
    // A "Cause:" line means the process did report an error (a named one that no row above knows): it is not an unexplained exit.
    // A process ended from outside keeps its own card below: another level would not help.
    const exit = /^Cause: /m.test(text) ? null : /FreeVideo generation failed \(exit (-?\d+)\)/.exec(text);
    const killed = !!exit && [137, -9, 3221225786].includes(Number(exit[1]));
    // Only here, after every more specific card: memory, disk or an output folder are not solved by another level.
    if (!killed && /^FreeVideo generation failed(?: \(exit -?\d+\))?$/m.test(text)
        && /^FAST_MODE_FAILED: The fastest mode could not run\.$/m.test(text))
        return row('fast-mode-failed', ['The Fast level did not finish', '极速档未能完成生成'],
            ['Switch to the Light level and generate again.', '请改用轻量档后重新生成。'],
            ['Send us the report and we\'ll tune FreeVideo for your device.', '把报告发给我们，我们会针对你的设备专门优化。']);
    if (exit) {
        return row('process-exit', ['Generation stopped unexpectedly', '生成意外中断'],
            killed ? ['The system or another program ended the generation.', '生成被系统或其他程序结束。']
                   : ['The program that makes the video quit unexpectedly. FreeVideo is still running.', '生成视频的程序意外退出，FreeVideo 仍在运行。'],
            killed ? ['Generate again. Send us the report and we\'ll tune FreeVideo for your device.',
                      '请重新生成。把报告发给我们，我们会针对你的设备专门优化。']
                   : ['Generate again. Send us the report and we\'ll tune FreeVideo for your device.',
                      '请重新生成。把报告发给我们，我们会针对你的设备专门优化。']);
    }
    return row('unknown', ['Generation stopped', '生成已停止'],
        ['', ''], ['', '']);
}

let activeDialog = null;
function walkText(root) {
    const nodes = [], walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) nodes.push(node);
    return nodes;
}
function trimEnd(p) {
    const nodes = walkText(p), last = nodes[nodes.length - 1];
    if (last) last.data = last.data.replace(/[\s\u2060]+$/, '');
}

/** The failure dialog (s9 frames r3/r4): what happened and what to do end where they end, and the ask to send the report is a line of its own under them. */
function reportAskLine(card, t) {
    const ask = t('Send us the report and we\'ll tune FreeVideo for your device.', '把报告发给我们，我们会针对你的设备专门优化。');
    const texts = [...card.querySelectorAll('p')].filter(p => !p.closest('details') && !p.hidden && p.textContent.trim()
        && !p.matches('.fv-failure-location, .fv-failure-privacy, [role=status]'));
    if (!texts.length || !texts.some(p => p.textContent.includes(ask)) && !card.querySelector('p.fv-failure-next')) return;
    // The line of what fits now already says what to do: the sentence after it is cut in the dialog.
    const marked = t(...PLAN_FITS, {sizes: '\u0001'}), at = marked.indexOf('\u0001'), stop = marked.slice(at).search(/[.。]/);
    const tail = at >= 0 && stop >= 0 ? marked.slice(at + stop + 1).trim() : '';
    // Only the text nodes are edited: a paragraph may hold other elements (a word-break, a held word) that textContent would wipe.
    const cut = (p, text) => {
        for (const node of walkText(p)) if (node.data.includes(text)) { node.data = node.data.replace(text, ''); return true; }
        return false;
    };
    for (const p of texts) if (tail && p.textContent.includes(tail)) { cut(p, tail); trimEnd(p); }
    for (const p of texts) if (p.textContent.includes(ask)) { cut(p, ask); trimEnd(p); if (!p.textContent.trim()) p.hidden = true; }
    const shown = texts.filter(p => !p.hidden), last = shown[shown.length - 1];
    // What is left of "Try again." after the ask is cut off joins the sentence before it, as one paragraph of the frame
    // (a space between them where the language puts one).
    if (shown.length > 1 && last.classList.contains('fv-failure-next') && last.textContent.trim() === t('Try again.', '请重试。')) {
        const before = shown[shown.length - 2];
        // The sentence before it already says to try again ("Try again once it is back."): not said twice.
        if (!/try again|请重试/i.test(before.textContent)) before.append((/[\x21-\x7e]$/.test(before.textContent) ? ' ' : '') + last.textContent.trim());
        last.hidden = true;
    }
    const line = document.createElement('p'); line.className = 'fv-failure-next fv-failure-ask'; line.textContent = ask;
    (shown.filter(p => !p.hidden).pop() ?? card.firstElementChild).after(line);
}

function showFailureDialog(report, t) {
    // Both graph and Studio receive execution_error. Show one modal for that
    // event, above the Studio modal if it is open, with keyboard dismissal.
    const identity = report.stage + '\n' + report.details;
    if (activeDialog?.open && activeDialog.freevideoError === identity) return;
    activeDialog?.close();
    const dialog = document.createElement('dialog'); dialog.className = 'fv-failure-dialog';
    dialog.freevideoError = identity;
    dialog.setAttribute('aria-label', t('FreeVideo error', 'FreeVideo 错误'));
    const panel = createErrorPanel(t); panel.show(report, false);
    reportAskLine(panel.element, t);
    // The dialog has no run's report to download; submitting stays on the failure card.
    const reportButton = diagnosticReports.has(report) ? panel.element.querySelector('.fv-failure-github:not([data-lora])') : null;
    reportButton?.remove();
    const close = document.createElement('button'); close.type = 'button'; close.className = 'fv-failure-primary';
    close.textContent = t('Close', '关闭'); close.onclick = () => dialog.close();
    // The title has its own line; the secondary buttons sit at the left of the bottom row, the main button at the right.
    const footer = document.createElement('div'); footer.className = 'fv-failure-footer';
    const actions = panel.element.querySelector('.fv-failure-actions');
    actions.classList.add('fv-failure-buttons');
    footer.append(actions, close);
    if (panel.element.freevideoKind === 'browser-extension') {
        // The steps end with a reload: that is the main button.
        actions.querySelector('.fv-failure-reload')?.remove();
        const reload = document.createElement('button'); reload.type = 'button'; reload.className = 'fv-failure-primary';
        reload.textContent = t('Reload page', '刷新页面'); reload.autofocus = true; reload.onclick = () => globalThis.location?.reload();
        close.className = ''; footer.append(reload);
    } else close.autofocus = true;
    dialog.append(panel.element, footer);
    dialog.onclose = () => { if (activeDialog === dialog) activeDialog = null; dialog.remove(); };
    document.body.append(dialog);
    if (typeof dialog.showModal !== 'function') { dialog.remove(); return; }
    activeDialog = dialog; dialog.showModal();
}

// A video cut off by a restart or a power loss (its line in the finished-job record carries the id of its diagnostic
// report): there is no generation screen to go back to, so this says what happened and gives the report.
export function showCutOffVideo(t, {report, fetchApi}) {
    ensureFailureStyle();
    activeDialog?.close();
    const name = t("The video didn't finish", '这段视频未完成');
    const dialog = document.createElement('dialog'); dialog.className = 'fv-failure-dialog'; dialog.setAttribute('aria-label', name);
    const card = document.createElement('section'); card.className = 'fv-failure fv-failure-cut-off';
    const head = document.createElement('div'); head.className = 'fv-failure-head';
    const title = document.createElement('strong'); title.textContent = name; head.append(title);
    const explanation = document.createElement('p');
    // One video with no finished part to point to: a long video made in parts never gets here (job_record.running).
    explanation.textContent = t('FreeVideo restarted while this video was being generated, so it was not finished. Generate it again.', 'FreeVideo 在生成过程中重新启动，这段视频未能完成，请重新生成。');
    holdShortWordsIn(explanation);
    // Chinese lines break between phrases, not inside a word (see the CSS).
    card.lang = pageLanguage();
    const status = document.createElement('p'); status.setAttribute('role', 'status'); status.hidden = true;
    card.append(head, explanation, status);
    const footer = document.createElement('div'); footer.className = 'fv-failure-footer';
    const actions = document.createElement('div'); actions.className = 'fv-failure-actions fv-failure-buttons';
    const download = document.createElement('button'); download.type = 'button'; download.textContent = t('Export report', '导出报告');
    const github = document.createElement('button'); github.type = 'button'; github.className = 'fv-failure-github';
    github.textContent = t('Report a problem', '提交问题');
    const fetchReport = async () => {
        const response = await fetchApi(`/freevideo/report/${encodeURIComponent(report)}`, {cache: 'no-store'});
        if (!response.ok) throw reportFetchError(response);
        return response.blob();
    };
    const save = async (button, then) => {
        button.disabled = true; status.hidden = false; status.textContent = t('Preparing report…', '正在整理报告…');
        try {
            const blob = await fetchReport();
            await saveReport(blob);
            status.hidden = true; button.disabled = false;
            if (dialog.open) then?.(blob);
        } catch (error) {
            status.textContent = error?.gone ? t(...REPORT_GONE) : t('The report is unavailable. Try again.', '报告暂不可用，请重试。');
            button.disabled = Boolean(error?.gone);
        }
    };
    download.onclick = () => save(download);
    // As on a failure card: the file is saved first, and the tip opens the form it is dragged into.
    github.onclick = () => save(github, blob => showReportTip(footer, github, t,
        {mode: 'downloaded', submit: () => reportIssue(async () => blob, null, {save: false})}));
    actions.append(download, github);
    const close = document.createElement('button'); close.type = 'button'; close.className = 'fv-failure-primary';
    close.textContent = t('Close', '关闭'); close.autofocus = true; close.onclick = () => dialog.close();
    footer.append(actions, close);
    dialog.append(card, footer);
    dialog.onclose = () => { if (activeDialog === dialog) activeDialog = null; dialog.remove(); };
    document.body.append(dialog);
    if (typeof dialog.showModal !== 'function') { dialog.remove(); return; }
    activeDialog = dialog; dialog.showModal();
}

// PyTorch ends its MPS out-of-memory message by suggesting a watermark setting
// that may make the system fail; the card advises otherwise. Only the shown
// cause drops it: the technical details and the report keep the original text.
const shownCause = text => text.replace(/\s*Use PYTORCH_MPS_HIGH_WATERMARK_RATIO=[\d.]+ to disable upper limit for memory allocations(?: \(may cause system failure\))?\.?/g, '');

/** The written title and explanation for a report, and whether it gets the packaged layout (not a rejected input). */
export function adviceFor(report, t, value) {
    const advice = report.browser_extension
        ? browserExtensionAdvice(report.browser_extension, t)
        : failureAdvice(report.details, t, report.known_error ?? null);
    // A dropped connection reads as one sentence; the browser's own wording stays in the details.
    if (advice.kind === 'unknown' && isNetworkTypeError(value) && ['submission', 'queue'].includes(report.stage)) {
        const stopped = engineNotRunning(report.connection), silent = engineNotResponding(report.connection);
        Object.assign(advice, {kind: 'connection',
            title: stopped && awayForKind() ? awayText(t) : stopped ? t('FreeVideo has stopped', 'FreeVideo 已停止运行')
                : silent ? t('FreeVideo is not responding', 'FreeVideo 没有响应') : t('Lost the connection to FreeVideo', '与 FreeVideo 的连接已断开'),
            // Not answered: the engine may already hold the task, so the next step is the timeout card's own (look in the
            // queue first) and not the plain "try again", which could queue it twice.
            summary: stopped && awayForKind() ? t('The page reconnects by itself.', '页面会自动恢复。') : stopped ? (stoppedFromLauncher() ? stoppedFromLauncherText(t) : engineNotRunningText(t)) : silent ? engineNotRespondingText(t) : connectionLostText(t), action: silent ? requestTimeoutAction(t, report.stage) : ''});
    }
    // A request that was not answered in time: the card says so and what to check, instead of a bare title.
    if (advice.kind === 'unknown' && ['submission', 'queue'].includes(report.stage)
        && (isRequestTimeout(value) || report.exception_type === 'TimeoutError')) {
        Object.assign(advice, {kind: 'timeout', title: t('FreeVideo did not answer in time', 'FreeVideo 未在规定时间内应答'), summary: requestTimeoutText(t, report.stage), action: requestTimeoutAction(t, report.stage)});
    }
    if (report.stage === 'submission' && advice.kind === 'unknown') {
        advice.title = t('The task could not be submitted', '任务提交失败');
        advice.summary = '';
    }
    if (report.stage === 'queue' && advice.kind === 'unknown') {
        advice.title = t('The queue operation did not complete', '队列操作未完成');
        advice.summary = t('Check that FreeVideo is still running and connected, then retry.', '请确认 FreeVideo 仍在运行、连接正常后重试。');
    }
    // The name comes from the error as it arrived; a card shown again from its report says it without one.
    const media = advice.kind === 'media-missing' ? missingMedia(value) : null;
    if (media) advice.summary = t('"{media}" could not be found. Upload or select it again, then generate.', '素材“{media}”已不存在，请重新上传或选择后再生成。', { media });
    // Every failure except a rejected input (which the user fixes in place) has one layout: written title,
    // Export report / Submit to GitHub, the raw error only inside the technical details.
    const generated = !['validation', 'media-missing'].includes(advice.kind);
    // A generation that stopped without a known cause is named by the stage it stopped in.
    if (generated && advice.kind === 'unknown' && report.stage === 'execution') {
        const stage = failureStage(report);
        advice.title = stage ? t('Generation did not finish: {stage}', '生成未完成：{stage}', { stage: t(...stage.slice(0, 2)) }) : t('Generation did not finish', '生成未完成');
    }
    return {advice, generated};
}

// route: where a generation's diagnostic report comes from ({download, fetch, version, has}); without it the
// button opens the feedback form.
function ensureFailureStyle() {
    skin();
    if (!document.getElementById('freevideo-error-style')) {
        const style = document.createElement('style'); style.id = 'freevideo-error-style';
        style.textContent = `.fv-failure{border:1px solid var(--fv-danger,#dc7c7c);border-radius:var(--fv-r-md,12px);padding:12px 14px;margin:10px 0;text-align:left;min-width:0}
.fv-failure[hidden],.fv-failure button[hidden]{display:none!important}.fv-failure-head{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:12px;margin-bottom:8px}.fv-failure-actions{display:flex;flex-wrap:wrap;gap:8px}
.fv-failure textarea{box-sizing:border-box;width:100%;height:180px;min-height:100px;resize:vertical;border:1px solid var(--fv-border,#45454a);border-radius:var(--fv-r-sm,8px);background:var(--fv-bg,#202126);color:var(--fv-ink,#eee);font:12px/1.5 monospace;padding:9px;white-space:pre-wrap}
.fv-failure button,.fv-failure-dialog>button{min-height:var(--fv-h-sm,32px);border:1px solid var(--fv-border,#45454a);border-radius:var(--fv-r-sm,8px);background:var(--fv-raised,#303138);color:var(--fv-ink,#eee);padding:5px 12px;font:inherit;font-weight:var(--fv-medium,500);cursor:pointer}
.fv-failure p{font-size:14px;line-height:1.6;margin:8px 0}.fv-failure summary{cursor:pointer;margin-top:12px}.fv-failure .fv-failure-cause{white-space:pre-wrap;overflow-wrap:anywhere;max-height:240px;overflow:auto}.fv-failure .fv-failure-privacy{font-size:12px;color:var(--fv-muted,#bbb)}
.fv-failure code{display:inline-block;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:inherit;white-space:nowrap;background:var(--fv-raised);border-radius:var(--fv-r-xs,3px);padding:0 3px}
.fv-failure-dialog{box-sizing:border-box;font-size:14px;width:min(560px,94vw);max-height:88vh;overflow:auto;padding:22px 24px;border:1px solid var(--fv-border,#45454a);border-radius:var(--fv-r-lg,16px);background:var(--fv-bg,#202126);color:var(--fv-ink,#eee);box-shadow:0 24px 80px #0008}
.fv-failure-dialog::backdrop{background:#070a0db8;backdrop-filter:blur(6px)}.fv-failure-dialog>.fv-failure{border:0;margin:0 0 16px;padding:0}.fv-failure-dialog>button,.fv-failure-dialog .fv-failure-primary{display:block;margin-left:auto;background:var(--fv-accent,#6db8fa);border-color:var(--fv-accent,#6db8fa);color:var(--fv-bg,#111720);font-weight:var(--fv-semibold,600)}
.fv-failure-cut-off:lang(zh)>p{word-break:keep-all;overflow-wrap:anywhere}.fv-failure .fv-extension-steps{font-size:14px;line-height:1.6}.fv-failure-reload{order:-1}.fv-failure .fv-failure-copy{margin-top:8px}.fv-failure-footer{display:flex;flex-wrap:wrap;align-items:center;gap:8px}.fv-failure-footer>.fv-failure-actions{margin-right:auto}
.fv-failure-fold{border-top:1px solid var(--fv-border,#45454a);margin-top:12px;padding-top:2px}.fv-failure-fold>summary{display:flex;align-items:center;gap:8px;min-height:var(--fv-h-sm,32px);margin:0;list-style:none;cursor:pointer;color:var(--fv-muted,#bbb);font-size:13px}.fv-failure-fold>summary::-webkit-details-marker{display:none}
.fv-failure-chevron{flex:none;width:7px;height:7px;border-right:1.5px solid currentColor;border-bottom:1.5px solid currentColor;transform:rotate(-45deg);transition:transform .2s}.fv-failure-fold[open]>summary>.fv-failure-chevron{transform:rotate(45deg)}
.fv-failure-dialog .fv-failure-head{display:block;margin-bottom:6px}.fv-failure-dialog .fv-failure-head>strong{font-size:16px;line-height:1.5}
.fv-failure-buttons{display:flex;flex-wrap:wrap;align-items:center;gap:8px}.fv-failure-buttons>button{min-height:var(--fv-h-sm,32px);box-sizing:border-box;padding:5px 14px;border:1px solid var(--fv-border,#45454a);border-radius:var(--fv-r-sm,8px);background:var(--fv-raised,#303138);color:var(--fv-ink,#eee);font:inherit;font-size:13px;font-weight:var(--fv-medium,500);cursor:pointer;white-space:nowrap}
.fv-failure-footer button{min-height:var(--fv-h-sm,32px);border:1px solid var(--fv-border,#45454a);border-radius:var(--fv-r-sm,8px);background:var(--fv-raised,#303138);color:var(--fv-ink,#eee);padding:5px 12px;font:inherit;font-weight:var(--fv-medium,500);cursor:pointer}.fv-failure-footer .fv-failure-primary{margin-left:auto}`;
        document.head.append(style);
    }
}

// The fold row shared by every failure message (card, dialog, Agent chat): a chevron and "Technical details".
export function failureFold(t, text = '') {
    ensureFailureStyle();
    const disclosure = document.createElement('details'), summary = document.createElement('summary');
    disclosure.className = 'fv-failure-fold';
    const chevron = document.createElement('span'); chevron.className = 'fv-failure-chevron'; chevron.setAttribute('aria-hidden', 'true');
    summary.append(chevron, t('Technical details', '技术详情'));
    const body = document.createElement('p'); body.className = 'fv-failure-cause'; body.textContent = text;
    disclosure.append(summary, body);
    return disclosure;
}

export function createErrorPanel(t, route = null) {
    ensureFailureStyle();
    const element = document.createElement('section'); element.className = 'fv-failure'; element.hidden = true;
    const head = document.createElement('div'); head.className = 'fv-failure-head';
    const title = document.createElement('strong'); title.textContent = t('Generation failed', '生成失败');
    const copy = document.createElement('button'); copy.type = 'button'; copy.textContent = t('Copy error', '复制错误');
    const download = document.createElement('button'); download.type = 'button'; download.textContent = t('Export report', '导出报告');
    // A generation that stopped offers two buttons: the report file, or the same facts as a GitHub issue.
    const github = document.createElement('button'); github.type = 'button'; github.className = 'fv-failure-github';
    github.textContent = t('Report a problem', '提交问题');
    // Shown only for a browser extension, whose steps end with a reload.
    const reload = document.createElement('button'); reload.type = 'button'; reload.className = 'fv-failure-reload';
    reload.textContent = t('Reload page', '刷新页面'); reload.hidden = true; reload.onclick = () => globalThis.location?.reload();
    // Shown only when the advice says to repair in the page settings; a failure dialog closes so Settings is on top.
    const repair = repairButton(t, {before: () => element.closest('dialog.fv-failure-dialog')?.close()}); repair.hidden = true;
    const actions = document.createElement('div'); actions.className = 'fv-failure-actions';
    // Hover tips (tooltip.js): what each button does.
    for (const [button, name, use] of [[copy, t('Copy error', '复制错误'), t('Copy the error text to paste elsewhere', '复制错误文字，便于粘贴')],
        [download, t('Export report', '导出报告'), t('Save the error summary as a file', '把错误摘要保存为文件')],
        [github, t('Report a problem', '提交问题'), t('Send us the report so we can look', '把报告发给我们查看原因')],
        [reload, t('Reload page', '刷新页面'), t('Load the page again after the steps', '按上面的步骤处理后重新加载')]]) {
        button.dataset.fvTipName = name; button.dataset.fvTipUse = use;
    }
    // Last in the DOM, first on screen (CSS order), so copy stays the first child.
    actions.append(copy, download, reload, repair, github);
    const explanation = document.createElement('p'), action = document.createElement('p'); action.className = 'fv-failure-next';
    const location = document.createElement('p'), cause = document.createElement('p'); cause.className = 'fv-failure-cause';
    location.className = 'fv-failure-location';
    const privacy = document.createElement('p'); privacy.className = 'fv-failure-privacy';
    privacy.textContent = t('Paths and typed text are removed.', '已去掉路径和输入的文字。');
    const privacyInside = document.createElement('p'); privacyInside.className = 'fv-failure-privacy'; privacyInside.hidden = true;
    privacyInside.textContent = t('Paths and typed text are removed.', '已去掉路径和输入的文字。');
    const downloadStatus = document.createElement('p'); downloadStatus.setAttribute('role', 'status');
    let currentReport = null, githubLora = false, knownAdvice = '', adviceShown = false;
    const disclosure = document.createElement('details'), summary = document.createElement('summary');
    disclosure.className = 'fv-failure-fold';
    const chevron = document.createElement('span'); chevron.className = 'fv-failure-chevron'; chevron.setAttribute('aria-hidden', 'true');
    summary.append(chevron, t('Technical details', '技术详情'));
    const detailLocation = document.createElement('p'); detailLocation.className = 'fv-failure-location'; detailLocation.hidden = true;
    const detailCause = document.createElement('p'); detailCause.className = 'fv-failure-cause'; detailCause.hidden = true;
    const details = document.createElement('textarea'); details.readOnly = true;
    details.setAttribute('aria-label', t('Error details', '错误详情')); details.spellcheck = false;
    // The details box is as tall as its text, up to 220 px (then it scrolls): no empty lines under a short text (s9-03b).
    const fitDetails = () => { details.style.height = 'auto'; details.style.height = Math.min(220, details.scrollHeight + 2) + 'px'; };
    disclosure.addEventListener('toggle', () => { if (disclosure.open) fitDetails(); });
    const copyDetails = async button => {
        let copied = false;
        try { await navigator.clipboard.writeText(plainText(details.value)); copied = true; } catch {
            // Remote ComfyUI commonly uses plain HTTP, where Clipboard API is
            // unavailable. Keep selectable text even if the browser denies copy.
            disclosure.open = true; details.focus(); details.select();
            try { copied = document.execCommand('copy'); } catch { /* manual Ctrl+C */ }
        }
        button.textContent = copied ? t('Copied', '已复制') : t('Press Ctrl+C', '请按 Ctrl+C');
    };
    copy.onclick = () => copyDetails(copy);
    // A generation failure keeps the raw text inside the collapsed technical details, with its own copy button.
    const copyInside = document.createElement('button'); copyInside.type = 'button'; copyInside.className = 'fv-failure-copy';
    copyInside.hidden = true; copyInside.onclick = () => copyDetails(copyInside);
    // The issue address needs two browser-only modules. They load when the card is shown, so the click opens the
    // page at once (a page opened after waiting can be blocked as a pop-up).
    let issueModules = null;
    const loadIssueModules = () => import('./feedback.js').then(feedback => import('./updates.js').then(updates => { issueModules = {feedback, updates}; })).catch(() => {});
    const openFeedback = async () => {
        if (!issueModules) await loadIssueModules();
        if (!issueModules) return;
        const draft = failureIssue(currentReport, element.freevideoKind, {lora: githubLora, t, engineExit: engineExitForReport(), loopStalls: knownLoopStalls()});
        const url = issueModules.feedback.feedbackIssueURL(draft.text, issueModules.updates.productVersion(), draft.summary, draft.title);
        globalThis.open?.(url, '_blank', 'noopener');
    };
    github.onclick = async () => {
        if (!currentReport) return;
        // A known error that has its own advice shows it first, once per card; the way on stays one press away.
        const lead = knownAdvice && !adviceShown ? knownAdvice : '';
        if (lead) adviceShown = true;
        if (lead && !(route?.has() && diagnosticReports.has(currentReport) && !githubLora)) {
            if (!issueModules) await loadIssueModules();
            showReportTip(head, github, t, {mode: 'advice', lead, proceed: openFeedback});
            return;
        }
        // A generation with a diagnostic report goes the report route: save it, then the tip opens the form.
        if (route?.has() && diagnosticReports.has(currentReport) && !githubLora) {
            if (focusReportTip(head)) return;
            try { await route.download(); } catch { return; }
            showReportTip(head, github, t, {mode: 'downloaded', lead, submit: () => reportIssue(route.fetch, route.version(), {save: false})});
            return;
        }
        await openFeedback();
    };
    download.onclick = () => {
        if (!currentReport) return;
        let url, link;
        try {
            const payload = JSON.stringify(currentReport, null, 2) + '\n';
            url = URL.createObjectURL(new Blob([payload], {type: 'application/json;charset=utf-8'}));
            link = document.createElement('a'); link.href = url;
            link.download = 'freevideo-error-' + currentReport.created_at.replace(/[:.]/g, '-') + '.json';
            document.body.append(link); link.click();
            downloadStatus.textContent = t('Error summary download started.', '已开始下载错误摘要。');
        } catch {
            // Keep the same redacted JSON available even if downloads are
            // disabled by the browser or the page is served over plain HTTP.
            disclosure.open = true; details.value = JSON.stringify(currentReport, null, 2);
            details.focus(); details.select();
            downloadStatus.textContent = t('The download did not finish; select "Copy error" to copy the report below.', '下载未完成，可点“复制错误”复制下方报告。');
        } finally {
            link?.remove();
            if (url) setTimeout(() => URL.revokeObjectURL(url), 30000);
        }
    };
    disclosure.append(summary, detailLocation, detailCause, details, copyInside, privacyInside);
    const occupancy = document.createElement('p'); occupancy.className = 'fv-muted fv-other-usage-failure'; occupancy.hidden = true;
    head.append(title, actions); element.append(head, explanation, location, cause, action, occupancy, disclosure, privacy, downloadStatus);
    return {element, show(value, popup = true, context = {}) {
        const report = createErrorReport(value, context); currentReport = report;
        const {advice, generated} = adviceFor(report, t, value);
        occupancy.hidden = true; occupancy.textContent = '';
        if (['vram', 'ram', 'commit', 'resources'].includes(advice.kind)) {
            void readOtherUsage({failure: '1'}).then(notice => {
                if (currentReport !== report) return;
                occupancy.textContent = otherUsageText(notice, t, true);
                occupancy.hidden = !occupancy.textContent;
            });
        }
        title.textContent = advice.title; explanation.textContent = advice.summary; explanation.hidden = !advice.summary; action.textContent = advice.action;
        for (const node of [title, explanation, action]) holdShortWordsIn(node);
        element.querySelector('.fv-extension-steps')?.remove();
        if (advice.kind === 'browser-extension') action.after(extensionSteps(advice));
        knownAdvice = advice.plain && PLAIN_ERRORS.some(error => error.key === advice.kind) ? advice.summary : ''; adviceShown = false;
        hideReportTip(head);
        element.freevideoKind = advice.kind; reload.hidden = advice.kind !== 'browser-extension';
        action.hidden = !advice.action;
        const stage = report.stage === 'submission' ? t('Submitting task', '提交任务')
            : report.stage === 'queue' ? t('Queue operation', '队列操作') : t('Generating', '正在生成');
        location.textContent = stage + (report.http_status ? ` · HTTP ${report.http_status}` : '')
            + report.nodes.map(node => ` · ${node.type || t('Node', '节点')} #${node.id}`).join('');
        const reasons = report.nodes.flatMap(node => node.errors.map(error =>
            `${node.type || t('Node', '节点')} #${node.id}${error.input ? ' · ' + error.input : ''}: ${error.message}${error.details ? ': ' + error.details : ''}`));
        const causeText = shownCause(reasons.length ? reasons.join('\n') : [(report.shown ?? report).message, (report.shown ?? report).error_details].filter(Boolean).join('\n'));
        const internal = advice.kind === 'unknown' && !['submission', 'queue'].includes(report.stage);
        // A missing file is said in the explanation; where it happened and ComfyUI's wording stay in the technical details.
        const causeInDetails = generated || advice.kind === 'media-missing';
        location.hidden = causeInDetails; detailLocation.hidden = !causeInDetails;
        detailLocation.textContent = causeInDetails ? location.textContent : '';
        if (causeInDetails) location.textContent = '';
        cause.hidden = causeInDetails; detailCause.hidden = !causeInDetails;
        cause.textContent = causeInDetails ? '' : causeText;
        // The same text is already in the box below; showing it twice only repeats the Traceback.
        detailCause.textContent = ''; detailCause.hidden = true;
        details.value = (report.shown ?? report).details; disclosure.open = false; element.hidden = false;
        fitDetails();
        downloadStatus.textContent = '';
        download.hidden = diagnosticReports.has(report);
        if (internal && download.hidden) action.textContent = t('Send us the report and we\'ll tune FreeVideo for your device.', '把报告发给我们，我们会针对你的设备专门优化。');
        action.hidden = !action.textContent;
        repair.hidden = !pageRepair(action.textContent);
        privacy.textContent = download.hidden
            ? t('Select "Download report" in the preview to save the full diagnostic information.', '可在预览区点“下载报告”保存完整诊断信息。')
            : t('Paths and typed text are removed.', '已去掉路径和输入的文字。');
        copy.textContent = advice.kind === 'sampling-table' ? t('Copy details', '复制详情') : t('Copy error', '复制错误');
        // A generation failure shows two buttons; copying moves into the technical details.
        copy.hidden = generated; copyInside.hidden = !generated; copyInside.textContent = copy.textContent;
        // For a generation failure the note on removed text sits in the technical details, beside the copy button.
        privacy.hidden = generated; privacyInside.hidden = !generated;
        const lora = ['lora-unusable', 'lora-acceleration', 'lora-alpha', 'lora-int8'].includes(advice.kind);
        // An int8 limit is not a judgement, so there is no mistake to report.
        github.hidden = !generated || advice.kind === 'lora-int8'; githubLora = lora;
        github.textContent = lora ? t('Report a mistake', '报告误判') : t('Report a problem', '提交问题');
        github.toggleAttribute('data-lora', lora);
        // Every card says what happened and what to do next: a cause that could not be named says so and points at
        // the original error, and a card without advice ends with the way to try again or send the report.
        if (generated && advice.kind === 'unknown' && !explanation.textContent) {
            explanation.textContent = t('The cause could not be identified automatically. The original error is in Technical details.', '未能自动识别原因，原始错误见“技术详情”。');
            explanation.hidden = false;
        }
        // Another task holding the engine is not a fault: its card says what to wait for, with no "try again" sentence.
        if (generated && !action.textContent && advice.kind !== 'engine-busy') {
            action.textContent = t('Try again. Send us the report and we\'ll tune FreeVideo for your device.', '请重试。把报告发给我们，我们会针对你的设备专门优化。');
            action.hidden = false;
        }
        if (generated && typeof window !== 'undefined') loadIssueModules();
        if (popup) showFailureDialog(report, t);
        return report;
    }, clear() { currentReport = null; details.value = ''; element.hidden = true; }};
}

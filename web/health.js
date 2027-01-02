// Checks that FreeVideo's page loaded completely and says what is wrong when
// it did not: which file, why, and what to do. It imports nothing at load and
// styles itself inline, so it still runs when every other FreeVideo file fails.
// Other FreeVideo files report through `window.__freevideoHealth.push(...)`.
// The shared browser-extension check and error advice load only once the page
// check runs, after the listeners are installed; each may fail on its own.
let extensionUI = null, errorUI = null;
const base = new URL('./', import.meta.url);
const query = new URLSearchParams(location.search);
// The language rule of web/i18n.js, written out here because this file imports nothing at load: it must still run and
// report when i18n.js itself fails to load. tests/i18n_runtime.mjs checks that the two agree.
const language = query.get('freevideo_lang');
const cn = /^zh([-_]|$)/i.test(language || '') || (!language && String(navigator.language || '').toLowerCase().startsWith('zh'));
const t = (en, zh) => cn ? zh : en;
// t for the other modules' texts, which hold {name} placeholders.
const filled = (en, zh, values) => (cn ? zh : en).replace(/\{(\w+)\}/g, (whole, name) => values && Object.hasOwn(values, name) ? String(values[name]) : whole);
// launcher.js removes this flag during setup; read it before that.
let launchVisit = query.get('freevideo') === 'launch';
// A refresh of the tab the launcher opened: the address no longer has the flag, but the tab keeps freevideo.launched
// (launch_visit.js, read here directly because this file imports nothing at load). Whether it counts as the launch is
// decided in check(), as launcher.js decides it.
const launchMark = !launchVisit && (() => {
    try { return sessionStorage.getItem('freevideo.launched') === '1'; } catch { return false; }
})();
// Every script this folder ships; a test keeps the list in step with web/*.js.
export const MODULES = ['video_enlarge.js', 'batch_line_media.js', 'user_store_mirror.js', 'audio_original.js', 'chat_data.js', 'phone_model.js', 'asked_words.js', 'phone.js', 'lan_access.js', 'model_limits.js', 'monitor_panel.js', 'qrcodegen.js', 'agent_activity.js', 'agent_tasks.js', 'agent_confirm_settings.js', 'private_pin.js', 'private_settings.js', 'agent_connect.js', 'agent_session.js', 'autopilot.js', 'autopilot_chat.js', 'chat_attachments.js', 'autopilot_conversations.js', 'browser_extension.js', 'busy_tasks.js', 'caret_rect.js', 'chain_support.js', 'chain_rules.js', 'timed_prompt.js', 'capability_view.js', 'cast_generate.js', 'cast_mention.js', 'cast_names.js', 'cast_overlay.js', 'cast_source.js', 'compatibility.js', 'entry_showcase.js', 'engine_exit.js', 'error_panel.js', 'first_run_guide.js', 'fonts.js', 'freevideo.js', 'generation_progress.js',
    'editor.js', 'editor_actions.js', 'editor_lifecycle.js', 'editor_untitled.js', 'editor_adjust.js', 'editor_adjust_picture.js', 'editor_picture_fields.js', 'editor_picture_session.js', 'editor_preview_picture.js', 'editor_entry.js', 'editor_expand.js', 'editor_export_dialog.js', 'editor_first_frame.js', 'editor_media_references.js', 'editor_references.js', 'middle_frames.js', 'editor_genbar.js', 'editor_duration.js', 'editor_geometry.js', 'editor_library.js', 'editor_menu.js', 'editor_stems.js', 'editor_record.js', 'editor_record_model.js', 'editor_voice.js', 'editor_voice_install.js', 'editor_voice_model.js', 'editor_voice_store.js', 'editor_model.js', 'editor_frame.js', 'editor_player.js', 'editor_room.js', 'editor_select.js', 'editor_state.js', 'editor_store.js', 'editor_tracks.js', 'editor_generation.js', 'editor_transport.js', 'editor_transport_model.js', 'editor_audio.js', 'editor_audio_model.js', 'editor_audio_notes.js', 'editor_audio_replace.js', 'editor_audio_rules.js', 'editor_music.js', 'editor_music_model.js', 'editor_speed.js', 'editor_speed_model.js', 'editor_failure.js', 'editor_header_fit.js', 'studio_header_fit.js',
    'editor_loader.js', 'editor_text_coverage.js', 'editor_text.js', 'editor_toolbar_more.js', 'editor_text_model.js', 'editor_text_layout.js', 'editor_notes.js', 'editor_icons.js', 'dialog_keys.js', 'dom_quiet.js', 'done_notify.js', 'file_failure.js', 'has_mirror.js', 'failure_issue.js', 'feedback.js', 'frame_sizes.js', 'health.js', 'i18n.js', 'image_commands.js', 'random_id.js', 'clipboard_text.js', 'image_editor.js', 'image_editor_engine.js', 'image_generation.js', 'image_lora.js', 'image_view.js', 'launch_visit.js', 'launcher.js', 'length_plan.js', 'lora_triggers.js', 'lora_check.js', 'library.js', 'motion.js', 'native_errors.js', 'translate_guard.js', 'output_download.js', 'port_notice.js', 'preview_scene.js', 'panel_shell.js',
    'progress_connection.js', 'prompt_draft.js', 'prompt_enhance.js', 'prompt_references.js', 'prompt_sections.js', 'prompt_terms.js', 'request_assets.js', 'repair_hint.js', 'report_ask.js', 'report_issue.js', 'report_source.js', 'issue_button.js', 'studio_recent.js', 'media_queue.js', 'work_media.js', 'task_groups.js',
    'result_actions.js', 'result_reuse.js', 'reuse_media.js', 'sampling_effort.js', 'node_options.js', 'pass_mode.js','setup.js', 'share.js', 'share_layout.js', 'shown_prompt.js', 'studio.js', 'studio_chain.js', 'studio_extend.js', 'studio_length.js', 'first_frame_row.js', 'replace_person.js', 'replace_state.js', 'reference_words.js', 'optional_inputs.js', 'other_usage.js', 'studio_queue.js', 'studio_size.js',
    'toolbar_position.js', 'updates.js', 'update_reload.js', 'video_model.js', 'view_navigation.js', 'whatsnew.js', 'whatsnew_pages.js', 'whatsnew_peaks.js', 'wordmark.js', 'workspace_restore.js', 'cast_library.js', 'media_upload.js', 'whitebox_encode.js', 'whitebox_mp4.js', 'whitebox_recording.js', 'whitebox_render.js', 'whitebox_scenes.js', 'whitebox_worker.js',
    'empty_prompt_notice.js', 'feature_tour.js', 'feature_tour_content.js', 'i18n_tables.js', 'howto.js', 'swap_lora.js', 'fast_pack.js', 'sound_bubble.js', 'tour_goto.js', 'tour_try.js', 'tutorial_book.js', 'tutorial_book_content.js',
    'shell.js', 'tooltip.js', 'tooltip_copy.js',
    'library_meta.js', 'library_kept.js', 'cast_room.js',
    'editor_tracks_tips.js', 'tip_words.js', 'cut_tip.js', 'field_note.js', 'image_view_layout.js',
    'task_store.js', 'task_float.js',
    'image_view_ui.js', 'studio_columns.js', 'image_view_size.js', 'picture_models.js', 'model_licences.js', 'image_view_models.js', 'image_view_history.js', 'image_view_prompts.js', 'image_view_compare.js', 'image_view_queue.js', 'image_view_mentions.js', 'image_view_warm.js', 'image_view_viewer.js', 'image_view_lora.js', 'work_column.js', 'picture_url.js', 'studio_right_column.js', 'studio_works.js', 'stage_gone.js',
    'palette.js', 'picture_zoom.js', 'global_search.js', 'notifications.js', 'shortcuts.js', 'context_menu.js',
    'studio_console.js', 'studio_stage.js', 'prompt_library.js',
    'autopilot_panels.js', 'autopilot_tips.js', 'autopilot_history.js', 'a11y.js', 'topbar.js', 'view_switch_place.js', 'view_navigation_fit.js', 'editor_tips.js', 'editor_narration.js', 'editor_narration_model.js', 'editor_speech_model.js', 'editor_beats_model.js', 'empty_frame.js', 'studio_compare.js', 'image_library.js', 'fv_select.js', 'preview_style.js',
    'feature_tour_layer.js', 'settings_room.js', 'settings_kit.js', 'settings_words.js', 'language_picker.js',
    'image_works.js', 'cast_photo.js', 'editor_opening.js', 'editor_poster.js', 'topbar_state.js', 'preload_setting.js', 'private_offers.js', 'proxy_proof.js', 'cast_face_crop.js', 'cast_from_image.js', 'context_fallback.js', 'studio_warm.js',
    'pose_body.js', 'pose_props.js', 'pose_stage.js', 'pose_tool.js', 'release_media.js', 'ui_speed.js',
    'lora_menu.js', 'upscale_offer.js', 'run_device.js', 'topbar_machines.js', 'user_message.js', 'workflow_drafts.js', 'comfy_templates.js'];
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
let visibleAt = 0;
async function waitForVisible() {
    for (;;) {
        if (document.hidden) await new Promise(resolve => {
            const visible = () => {
                if (document.hidden) return;
                document.removeEventListener('visibilitychange', visible);
                resolve();
            };
            document.addEventListener('visibilitychange', visible);
        });
        // Let the animation frame that opens the workspace run first.
        const remaining = 1500 - (Date.now() - visibleAt);
        if (remaining > 0) { await sleep(remaining); continue; }
        if (!document.hidden) return;
    }
}
// A file the browser failed to load stays failed for the page's lifetime even
// once the server sends it again, and a plain reload can take the same broken
// copy from the HTTP cache. So when every script is reachable but some would
// not run, the page refreshes the cache and reloads itself once.
const RETRY_KEY = 'freevideo.page-retry';
const RETRY_WINDOW = 5 * 60000;
// null when this browser keeps no session storage: then nothing retries.
const retryRecord = (() => {
    try { return JSON.parse(sessionStorage.getItem(RETRY_KEY) || '{}') || {}; } catch { return null; }
})();
const retried = !!retryRecord && Date.now() - (Number(retryRecord.at) || 0) < RETRY_WINDOW;
// Any click or key outside FreeVideo's own panels: a reload could lose edits.
let touched = false;
const fileName = url => decodeURIComponent(String(url).split(/[?#]/)[0].split('/').pop() || String(url));
// ComfyUI names a failed extension by the address in its list, which is relative ("/extensions/FreeVideo/x.js").
const ours = url => { if (typeof url !== 'string') return false; try { return new URL(url, location.href).href.startsWith(base.href); } catch { return false; } };

// Errors seen while the page loads: failed files, and console errors from
// ComfyUI that name the extension or file that failed.
const seen = [];
const note = (kind, text, extra = {}) => { if (seen.length < 60) seen.push({kind, text: String(text).slice(0, 500), ...extra}); };
// Browser-extension frames without query or fragment, and user scripts by file
// name only: enough to name the culprit, never a private URL, path or token.
const extensionFrames = text => [...new Set(String(text || '').match(
    /(?:chrome|moz|safari-web)-extension:\/\/[^\s)?#'"]+|[^\s()'"?#/\\]+\.user\.js\b|ERR_BLOCKED_BY_CLIENT/gi) || [])].slice(0, 5);
// Recent extension evidence for the shared check, kept apart from what is
// reported and timed so an old console error cannot explain a later failure.
const extensionSeen = [];
const describe = value => value instanceof Error ? [`${value.name}: ${value.message}`, ...extensionFrames(value.stack)].join('\n')
    : value && typeof value === 'object' && value.error instanceof Error ? describe(value.error)
    : typeof value === 'string' ? value : (() => { try { return JSON.stringify(value); } catch { return String(value); } })();
const consoleError = console.error;
const reports = [];
let listener = null;
function receive(item) {
    if (!item || typeof item !== 'object') return;
    reports.push(item);
    listener?.(item);
}

// Only the first copy of this file listens; see the end of the file.
function install() {
    const touch = event => { if (!event.target?.closest?.('.fv-studio, .fv-health')) touched = true; };
    addEventListener('pointerdown', touch, true); addEventListener('keydown', touch, true);
    addEventListener('error', event => {
        const target = event.target;
        if (target && target !== window && (target.href || target.src)) note('resource', target.href || target.src, {url: target.href || target.src});
        else if (event.filename && ours(event.filename)) note('script', `${fileName(event.filename)}: ${event.message}`);
    }, true);
    addEventListener('unhandledrejection', event => {
        const reason = event.reason;
        if (!String(reason?.stack || '').includes(base.href)) return;
        // A script that handled the rejection (preventDefault) has dealt with it: decide after every listener has run.
        setTimeout(() => { if (!event.defaultPrevented) note('script', describe(reason)); });
    });
    console.error = function (...args) {
        try {
            const text = args.map(describe).join(' ');
            const frames = extensionFrames(text);
            if (frames.length) {
                extensionSeen.push({at: Date.now(), text: frames.join('\n')});
                if (extensionSeen.length > 20) extensionSeen.shift();
            }
            if (/Error loading extension|Error calling extension|already registered|Failed to fetch dynamically imported module|does not provide an export/i.test(text)
                || text.includes(base.pathname)) note('console', text);
            else if (frames.length) note('console', frames.join('\n'));
        } catch { /* Never interfere with the page's own logging. */ }
        return consoleError.apply(this, args);
    };
    // Files that loaded first queued their reports in an array.
    const queued = Array.isArray(window.__freevideoHealth) ? window.__freevideoHealth : [];
    window.__freevideoHealth = {push: receive};
    for (const item of queued) receive(item);
}

const comfy = () => window.app?.graph ? window.app : window.comfyAPI?.app?.app?.graph ? window.comfyAPI.app.app : null;
const hasGenerate = graph => (graph?._nodes || graph?.nodes || []).some(n => n.comfyClass === 'FreeVideoGenerate' || n.type === 'FreeVideoGenerate');
const studioWorkflow = graph => hasGenerate(graph) && !!graph?.extra?.freevideo_studio;
const preferredView = () => { try { return localStorage.getItem('freevideo.view'); } catch { return null; } };
// The node view in front is the user's choice when any choice is on record: a switch this session, or a view kept from an
// earlier visit or version. A record that cannot be read or is not one of the other views counts too, so the card never
// comes up over a node view the user may have chosen. With no record, the node view is only where the page starts.
const OTHER_VIEWS = new Set(['studio', 'image', 'editor', 'autopilot']);
function choseNodes() {
    let kept;
    try { kept = localStorage.getItem('freevideo.view'); } catch { return true; }
    return kept !== null && !OTHER_VIEWS.has(kept);
}
async function waitFor(test, ms) {
    const end = Date.now() + ms;
    for (;;) {
        const value = test();
        if (value || Date.now() >= end) return value;
        await sleep(200);
    }
}

async function probe(url) {
    try {
        const response = await fetch(url, {cache: 'no-store'});
        return {status: response.status, ok: response.ok, type: (response.headers.get('content-type') || '').split(';')[0].trim()};
    } catch (error) {
        return {status: 0, ok: false, type: '', error: describe(error), exception: error};
    }
}

const ADVICE = {
    files: t('FreeVideo’s page files are missing or unreadable. In the FreeVideo launcher, open Settings and click Repair, then open FreeVideo again. Without the launcher, update the FreeVideo node and restart ComfyUI.',
        'FreeVideo 的网页文件缺失或无法读取。请在 FreeVideo 启动器的“设置”里点击“修复”，完成后重新打开。没有使用启动器时，请更新 FreeVideo 节点并重启 ComfyUI。'),
    type: t('ComfyUI sent the file with the wrong type, so the browser refused it. Restart ComfyUI. If it persists, use Report a problem.',
        'ComfyUI 发给浏览器的文件类型不对，浏览器拒绝使用。请重启 ComfyUI；仍然出现时，请点“提交问题”。'),
    browser: t('This browser cannot run FreeVideo. Open the same address in a current Chrome or Edge.',
        '当前浏览器无法运行 FreeVideo。请用最新版 Chrome 或 Edge 打开同一个地址。'),
    mixed: t('The browser mixed files from two FreeVideo versions. Press Ctrl+F5 to reload without the cache.',
        '浏览器混用了新旧两个版本的 FreeVideo 文件。请按 Ctrl+F5 强制刷新。'),
    duplicate: t('Keep custom_nodes/FreeVideo, move the other FreeVideo folders out of custom_nodes, then restart ComfyUI.',
        '请保留 custom_nodes/FreeVideo，把其他 FreeVideo 文件夹移出 custom_nodes，然后重启 ComfyUI。'),
    plugin: t('Another ComfyUI extension reported an error at the same time. Turn it off in ComfyUI Settings › Extensions, then reload.',
        '同时有其他 ComfyUI 插件报错。可在 ComfyUI“设置 › 扩展”里暂时停用它，然后刷新页面。'),
    reload: t('Reload the page. If it happens again, use Report a problem.',
        '请刷新页面。仍然出现时，请点“提交问题”。'),
    cache: t('FreeVideo already reloaded this page once with fresh copies of its files. Press Ctrl+F5. If it still fails, turn off browser extensions that block scripts on this page or open the same address in another browser. If that does not help, use Report a problem.',
        'FreeVideo 已经用重新下载的文件自动刷新过一次页面。请按 Ctrl+F5 强制刷新；仍然出现时，请停用会拦截此页面脚本的浏览器插件，或换一个浏览器打开同一地址。仍未解决时，请点“提交问题”。'),
    relaunch: t('Click Start in the FreeVideo launcher again.', '请在 FreeVideo 启动器里重新点击“启动”。'),
};

// Requests url the way a script (modulepreload) or a stylesheet (preload) is
// loaded, without running or applying it. The result is for this file alone:
// its load event does not wait for what it imports. true when it loads, false
// when the browser stops it, null when this browser cannot tell.
function loadsAs(kind, url) {
    const link = document.createElement('link');
    const rel = kind === 'script' ? 'modulepreload' : 'preload';
    if (!link.relList?.supports?.(rel)) return Promise.resolve(null);
    link.rel = rel;
    if (kind === 'style') link.as = 'style';
    return new Promise(resolve => {
        const done = value => { clearTimeout(timer); link.remove(); resolve(value); };
        const timer = setTimeout(() => done(null), 10000);
        link.onload = () => done(true); link.onerror = () => done(false);
        link.href = url; document.head.append(link);
    });
}
// An address this page has never requested: no module-map entry, no cached copy.
const freshURL = name => `${new URL(name, base).href}?freevideo-check=${Date.now()}`;
// Blocked: a new address that downloads with fetch but will not load as a
// script or stylesheet, which is what an ad blocker's rule for a file name
// does. false when it loads; null when the browser cannot tell or the address
// does not download either.
async function blockedAs(kind, name) {
    const url = freshURL(name), loads = await loadsAs(kind, url);
    if (loads !== false) return loads === null ? null : false;
    return (await probe(url)).ok ? true : null;
}
// The scripts among names that import a blocked one, directly or through another of them.
async function importers(names, blocked) {
    const reach = new Set(blocked), imports = new Map();
    await Promise.all(names.map(async name => {
        let text = '';
        try { text = await (await fetch(new URL(name, base), {cache: 'no-store'})).text(); } catch { /* Imports nothing we know of. */ }
        imports.set(name, [...text.matchAll(/\b(?:import|export)\b[^'"`;]*?\bfrom\s*['"]\.\/([\w.-]+\.js)['"]|\bimport\s*['"]\.\/([\w.-]+\.js)['"]/g)]
            .map(match => match[1] || match[2]));
    }));
    for (let grew = true; grew;) {
        grew = false;
        for (const [name, list] of imports) if (!reach.has(name) && list.some(item => reach.has(item))) { reach.add(name); grew = true; }
    }
    return names.filter(name => reach.has(name));
}
const listNames = names => names.length > 3 ? `${names.slice(0, 3).join(cn ? '、' : ', ')}${t(` and ${names.length - 3} more`, ` 等 ${names.length} 个文件`)}` : names.join(cn ? '、' : ', ');

// What the HTTP cache holds for a file, which is what a module load reads.
async function cachedCopy(url) {
    try {
        const response = await fetch(url, {cache: 'only-if-cached', mode: 'same-origin'});
        const type = (response.headers.get('content-type') || '').split(';')[0].trim() || 'no type';
        return `HTTP ${response.status} ${type}, ${(await response.arrayBuffer()).byteLength} bytes`;
    } catch { return 'none'; }
}

// One sentence per finding, naming the file and the reason.
async function diagnoseModules() {
    const found = [], fetched = new Map();
    for (const name of MODULES) {
        const url = new URL(name, base).href, result = await probe(url);
        fetched.set(name, result);
        if (!result.ok) {
            found.push({text: result.status
                ? t(`Script ${name} could not be loaded: the server answered HTTP ${result.status}.`, `脚本 ${name} 无法加载：服务器返回 HTTP ${result.status}。`)
                : t(`Script ${name} could not be loaded: ${result.error}.`, `脚本 ${name} 无法加载：${result.error}。`), advice: 'files', error: result.exception});
        } else if (!/javascript|ecmascript/i.test(result.type)) {
            found.push({text: t(`Script ${name} was refused: the server sent it as “${result.type || 'no type'}”.`,
                `脚本 ${name} 被浏览器拒绝：服务器发送的类型是“${result.type || '未标明'}”。`), advice: 'type'});
        }
    }
    if (found.length) return found;
    // Every file is reachable, so the browser refused one while linking or running it.
    const failed = new Map();
    for (const name of MODULES) {
        try { await import(new URL(name, base).href); } catch (error) {
            const message = describe(error);
            failed.set(message, [...(failed.get(message) || []), name]);
        }
    }
    const kindOf = message => /does not provide an export/.test(message) ? 'mixed'
        : /SyntaxError|Unexpected token|Unexpected identifier|is not a function|is not defined|is not a constructor/.test(message) ? 'browser' : 'reload';
    // A file that downloads but will not load as a script even from a new
    // address is blocked, by an ad blocker or another browser extension, and a
    // reload cannot help. The scripts that import it fail with it.
    const unloaded = [...failed].filter(([message]) => kindOf(message) === 'reload').flatMap(([, names]) => names);
    const results = await Promise.all(unloaded.map(name => blockedAs('script', name)));
    const blocked = unloaded.filter((name, index) => results[index] === true);
    const checks = unloaded.map((name, index) => `${name}: fetch HTTP ${fetched.get(name).status} ${fetched.get(name).type || 'no type'}; `
        + `as a script from a new address: ${results[index] ? 'blocked' : results[index] === false ? 'loads' : 'unknown'}`);
    if (blocked.length) {
        const dependents = await importers(unloaded.filter(name => !blocked.includes(name)), blocked);
        const named = new Set([...blocked, ...dependents]);
        for (const [message, names] of failed) {
            const rest = names.filter(name => !named.has(name));
            if (rest.length) failed.set(message, rest); else failed.delete(message);
        }
        // The card says what happened; the copied details keep the evidence.
        const more = dependents.length;
        if (more) checks.push(`could not run without ${blocked.join(', ')}: ${dependents.join(', ')}`);
        found.push({text: t(`The browser blocked ${listNames(blocked)}${more ? `, so ${more} more ${more === 1 ? 'script' : 'scripts'} could not run.` : '.'}`,
            `浏览器拦截了 ${listNames(blocked)}${more ? `，因此另有 ${more} 个脚本无法运行。` : '。'}`), advice: 'blocked', retry: false, checks});
    }
    for (const [message, names] of failed) {
        const kind = kindOf(message);
        const cache = [];
        for (const name of names) cache.push(`${name}: ${await cachedCopy(new URL(name, base).href)}`);
        // Reachable files the browser would not run, or old and new copies mixed:
        // fresh copies and one reload resolve both, unless a file is blocked.
        const retry = kind !== 'browser' && !blocked.length;
        found.push({text: t(`The browser could not run ${listNames(names)}: ${message}`, `浏览器无法运行 ${listNames(names)}：${message}`),
            advice: retry && retried ? 'cache' : kind, retry, cache, checks: found.length ? [] : checks});
    }
    return found;
}

// The shell's theme sets a probe token on :root for this check, so a material that changes the colours never reads as
// "styles do not apply". Without the token (an older theme), the panel colour is compared as before.
function themeApplied() {
    if (getComputedStyle(document.documentElement).getPropertyValue('--fv-theme-canary').trim() === 'ok') return true;
    const probe = document.createElement('div'); probe.className = 'fv-panel'; probe.hidden = true;
    document.body.append(probe);
    const value = getComputedStyle(probe).getPropertyValue('--fv-bg').trim();
    probe.remove();
    return value === '#111720';
}

const blockedSheet = name => ({text: t(`The browser blocked the stylesheet ${name}.`, `浏览器拦截了样式文件 ${name}。`), advice: 'blocked',
    checks: [`${name}: downloads with fetch; as a stylesheet from a new address: blocked`]});

async function diagnoseStyles() {
    if (themeApplied()) return [];
    const found = [];
    const links = [...document.querySelectorAll('link[rel="stylesheet"]')].filter(link => ours(link.href));
    const failed = new Set(seen.filter(row => row.kind === 'resource').map(row => row.url));
    for (const link of links) {
        // A stylesheet that failed still gets an empty sheet; ours are never empty.
        let loaded = false;
        try { loaded = !!link.sheet && link.sheet.cssRules.length > 0; } catch { loaded = !!link.sheet; }
        if (loaded && !failed.has(link.href)) continue;
        const name = fileName(link.href), result = await probe(link.href);
        found.push(!result.ok
            ? {text: t(`Stylesheet ${name} could not be loaded: ${result.status ? `HTTP ${result.status}` : result.error}.`,
                `样式文件 ${name} 无法加载：${result.status ? `HTTP ${result.status}` : result.error}。`), advice: 'files', error: result.exception}
            : result.type !== 'text/css'
                ? {text: t(`Stylesheet ${name} was refused: the server sent it as “${result.type || 'no type'}”.`,
                    `样式文件 ${name} 被浏览器拒绝：服务器发送的类型是“${result.type || '未标明'}”。`), advice: 'type'}
                : await blockedAs('style', name) ? blockedSheet(name)
                    : {text: t(`Stylesheet ${name} did not load.`, `样式文件 ${name} 没有生效。`), advice: 'reload'});
    }
    if (!found.length) {
        found.push({text: links.length
            ? t('FreeVideo’s styles loaded but do not apply; another extension may be overriding them.', 'FreeVideo 的样式已下载但没有生效，可能被其他插件的样式覆盖。')
            : t('FreeVideo’s styles were never requested.', 'FreeVideo 的样式文件没有被加载。'), advice: links.length ? 'plugin' : 'reload'});
    }
    return found;
}

// Every custom-node folder that serves FreeVideo's page, from ComfyUI's own list.
async function freevideoFolders() {
    for (const path of ['../../api/extensions', '../../extensions']) {
        try {
            const response = await fetch(new URL(path, base), {cache: 'no-store'});
            if (!response.ok) continue;
            const folders = (await response.json()).map(url => /\/extensions\/([^/]+)\/freevideo\.js$/.exec(String(url))?.[1]).filter(Boolean);
            return [...new Set(folders.map(decodeURIComponent))];
        } catch { /* Try the older route. */ }
    }
    return [];
}

// Errors from other extensions explain a failure only when ours failed too.
function pluginErrors() {
    const names = new Map();
    for (const row of seen) {
        const match = /Error (?:calling|loading) extension '?([^' ]+)'?(?: method '([^']+)')?/.exec(row.text);
        if (!match || match[1].startsWith('FreeVideo') || ours(match[1])) continue;
        if (!names.has(match[1])) names.set(match[1], row.text);
    }
    return [...names].slice(0, 3).map(([name, text]) => ({
        text: t(`Extension ${fileName(name)} reported an error: ${text.slice(0, 240)}`, `插件 ${fileName(name)} 报错：${text.slice(0, 240)}`), advice: 'plugin'}));
}

// Whenever the workflow in front has a FreeVideo node, the creative workspace
// or the toolbar that opens it must be on screen. The nodes still generate
// without them, so a page missing both looks like it works.
function onScreen(element) {
    if (!element?.isConnected || element.hidden) return false;
    const style = getComputedStyle(element);
    if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) return false;
    const box = element.getBoundingClientRect();
    return box.width > 0 && box.height > 0 && box.bottom > 0 && box.right > 0 && box.top < innerHeight && box.left < innerWidth;
}

// Unstyled, the toolbar sits in the page's flow under ComfyUI's full-window
// canvas: inside the window, sized, and invisible. Look at what is on top of
// its view switch; a dialog, menu, toast or this card only passes over it.
const OVERLAYS = 'dialog, [role="dialog"], [role="menu"], .p-dialog-mask, .p-overlay-mask, .p-toast, .litecontextmenu, .fv-health';
// Why a dialog that is open does not count as on screen, for the details of the report: which test it fails
// and the box and window it was measured against (no page content).
function whyOffScreen(element) {
    const style = getComputedStyle(element), box = element.getBoundingClientRect();
    const reason = !element.isConnected ? 'not in the page' : element.hidden ? 'hidden attribute'
        : style.display === 'none' ? 'display: none' : style.visibility === 'hidden' ? 'visibility: hidden'
        : Number(style.opacity) === 0 ? 'opacity: 0' : !(box.width > 0 && box.height > 0) ? 'no size' : 'outside the window';
    return `${reason}; box ${Math.round(box.left)},${Math.round(box.top)} ${Math.round(box.width)}x${Math.round(box.height)}; window ${innerWidth}x${innerHeight}`;
}
// A layer hides the toolbar only if it paints over it. ComfyUI's dimming
// backdrops and click-away layers (a dialog's shade, the help panel's) leave it
// visible underneath, so they are not a fault.
const SOLID = /^(canvas|video|img|iframe|object|embed|svg)$/i;
function alphaOf(color) {
    if (color === 'transparent') return 0;
    const slash = color.match(/\/\s*([\d.]+)(%?)\s*\)/);
    if (slash) return Number(slash[1]) / (slash[2] ? 100 : 1);
    const legacy = color.match(/^rgba\(([^)]*)\)/);
    const parts = legacy ? legacy[1].split(',') : [];
    return parts.length === 4 ? Number(parts[3]) : 1;
}
function paints(element) {
    const style = getComputedStyle(element);
    if (style.visibility === 'hidden' || Number(style.opacity) === 0) return false;
    return SOLID.test(element.tagName) || style.backgroundImage !== 'none'
        || alphaOf(style.backgroundColor) * Number(style.opacity) >= 0.9;
}
function coveredBy(bar) {
    // An open ComfyUI dialog (Templates, Settings, a confirmation) turns pointer events off for the page behind it, and
    // elementsFromPoint leaves such elements out: the toolbar would be missing from the stack and the first solid element
    // under it, such as ComfyUI's workflow tabs, would be named as its cover. The toolbar is judged once the dialog is closed.
    if (getComputedStyle(document.body).pointerEvents === 'none') return null;
    const box = (bar.querySelector('.fv-view-switch') || bar).getBoundingClientRect();
    const stack = document.elementsFromPoint(Math.min(innerWidth - 1, Math.max(0, box.left + box.width / 2)),
        Math.min(innerHeight - 1, Math.max(0, box.top + box.height / 2)));
    for (const top of stack) {
        if (bar.contains(top) || top.closest(OVERLAYS)) return null;
        if (paints(top)) return top;
    }
    return null;
}
const nameOf = element => `${element.tagName.toLowerCase()}${element.id ? `#${element.id}` : ''}`
    + `${[...element.classList].slice(0, 4).map(name => `.${name}`).join('')} (z-index ${getComputedStyle(element).zIndex})`;

// A video enlarged to full screen (the maximize button on a node's video, or
// the player's own) hides the rest of the page until it is left again.
function fullscreenOver(element) {
    const shown = document.fullscreenElement || document.webkitFullscreenElement;
    return !!shown && !shown.contains(element);
}

// Our sheets are same-origin and never empty: rules that cannot be read were not loaded.
function sheetLoaded(name) {
    const link = [...document.querySelectorAll('link[rel="stylesheet"]')].find(item => ours(item.href) && fileName(item.href) === name);
    if (!link || seen.some(row => row.kind === 'resource' && fileName(row.url || '') === name)) return false;
    try { return link.sheet.cssRules.length > 0; } catch { return false; }
}

// The shell is between pictures: a view switch or a held panel (holdWhile), the first-open cover, or a view
// dialog fading out. Nothing is judged then.
function inTransition() {
    return !!(window.FreeVideoShell?.switching?.() || document.documentElement.dataset.fvSwitching
        || document.querySelector('.fv-shell-cover') || document.querySelector('dialog[open][data-closing="true"]'));
}
// A FreeVideo surface is in front: any view (kept-alive ones underneath do not matter), Settings, Creations or another
// FreeVideo sheet that is on screen.
const surfaceOnScreen = () => [...document.querySelectorAll('dialog[open]')].some(dialog => /(^|\s)fv-/.test(dialog.className) && onScreen(dialog));
function workspaceProblem(app) {
    // Scripts that never started are already named by the load check.
    if (!window.FreeVideoUI?.ready || !hasGenerate(app.graph)) return null;
    const opening = document.querySelector('dialog.fv-workspace-opening[open]');
    if (opening && onScreen(opening)) return null;
    // The editor shares the studio shell; either view replaces the floating toolbar.
    const studio = document.querySelector('dialog.fv-editor[open]') || document.querySelector('dialog.fv-studio[open]');
    // Views stay open underneath the one in front (Create under Autopilot, for example); one on screen is enough.
    if (inTransition() || surfaceOnScreen()) return null;
    if (studio) return onScreen(studio) ? null
        : {text: t('The creative workspace is open but cannot be seen on the page.', '创作面板已经打开，但页面上看不到。'), advice: 'reload',
            state: `${nameOf(studio)}: ${whyOffScreen(studio)}`};
    const bar = document.querySelector('.fv-view-navigation');
    if (!bar) return {text: t('The FreeVideo toolbar that opens the creative workspace is missing from the page.', '页面上缺少 FreeVideo 工具栏，暂时无法用它打开创作面板。'), advice: 'reload'};
    const cover = onScreen(bar) ? coveredBy(bar) : null;
    if (onScreen(bar) && !cover) return null;
    // Its own stylesheet places it above the canvas.
    return sheetLoaded('view_navigation.css')
        ? {text: t('The FreeVideo toolbar that opens the creative workspace is hidden or covered by other page elements.', '打开创作面板的 FreeVideo 工具栏被页面上的其他元素隐藏或遮挡。'), advice: 'plugin',
            ...(cover && {cover: nameOf(cover)})}
        : {text: t('The FreeVideo toolbar that opens the creative workspace cannot be seen.',
            'FreeVideo 工具栏没有显示出来，暂时无法用它打开创作面板。'), advice: 'reload', sheet: 'view_navigation.css',
            checks: ['view_navigation.css: did not load']};
}

// Looks again as the page changes, such as another workflow coming to the
// front. A miss counts once it persists after the toolbar was asked to refresh.
// How long a launch may take to bring its workspace to the front before it is named missing, from the page's start.
// Far above what was measured (a few seconds), so a slow first start is never called a failure; tests shorten it.
const OPENING_LIMIT = 120000;
const openingLimit = () => Number(globalThis.__freevideoOpeningLimitMs) > 0 ? Number(globalThis.__freevideoOpeningLimitMs) : OPENING_LIMIT;
// A workspace (or the screen that says it is opening) is in front, or a FreeVideo surface is on screen.
const workspaceOpened = () => surfaceOnScreen()
    || ['dialog.fv-workspace-opening[open]', 'dialog.fv-editor[open]', 'dialog.fv-studio[open]'].some(selector => document.querySelector(selector));
// When the launch cover left and when the workspace came to the front, in seconds from the page's start: sent with the
// page check (numbers only) so diagnostic reports show how long a first start takes, to set OPENING_LIMIT from.
const openingTimes = {};
function trackOpening() {
    const timer = setInterval(() => {
        const now = Math.round(performance.now() / 100) / 10;
        if (openingTimes.cover_s === undefined && !document.querySelector('.fv-shell-cover')) openingTimes.cover_s = now;
        if (openingTimes.workspace_s === undefined && workspaceOpened()) openingTimes.workspace_s = now;
        if ((openingTimes.cover_s !== undefined && openingTimes.workspace_s !== undefined) || now > 600) clearInterval(timer);
    }, 250);
}
// A workspace that opens after it was named missing (a slow first start can take longer than the opening cover waits)
// takes the miss back: the card goes when nothing but other extensions' errors is left on it, and the launcher hears
// ready; otherwise the card stays with the rest. A workspace that never opens keeps the card.
function withdrawWhenOpened(missing) {
    const timer = setInterval(() => {
        if (!lastProblems.includes(missing)) { clearInterval(timer); return; }
        if (!workspaceOpened()) return;
        clearInterval(timer);
        const rest = lastProblems.filter(problem => problem !== missing);
        if (rest.every(problem => problem.advice === 'plugin')) { removeCard(); lastProblems = []; send('ready', []); }
        else { show(rest); send('error', rest); }
    }, 250);
}
async function watchWorkspace(app) {
    let missed = '', shown = '';
    for (;;) {
        await sleep(2500);
        if (document.hidden) continue;
        if (fullscreenOver(document.querySelector('.fv-view-navigation') || document.body)) { missed = ''; continue; }
        const problem = workspaceProblem(app);
        if (!problem) { missed = ''; continue; }
        if (missed !== problem.text) {
            missed = problem.text;
            window.dispatchEvent(new CustomEvent('freevideo-navigation-refresh'));
            continue;
        }
        if (shown === problem.text) continue;
        const named = problem.sheet && await blockedAs('style', problem.sheet) ? blockedSheet(problem.sheet) : problem;
        // The page can change while the stylesheet is checked.
        if (document.hidden || fullscreenOver(document.querySelector('.fv-view-navigation') || document.body)
            || workspaceProblem(app)?.text !== problem.text) continue;
        shown = problem.text;
        const problems = distinct([...lastProblems, named, ...reports.filter(item => item.type === 'error').map(reportText), ...pluginErrors()]);
        show(problems); send('error', problems);
    }
}

function reportText(item) {
    const where = {studio: t('The creative workspace could not open', '创作面板无法打开'),
        navigation: t('The FreeVideo toolbar could not be added', 'FreeVideo 工具栏未能加载'),
        progress: t('Live progress could not start', '生成进度无法更新'),
        updates: t('Update checks could not start', '更新检查无法启动'),
        launch: t('The FreeVideo workflow did not open', 'FreeVideo 工作流未能打开'),
        menu: t('FreeVideo could not be opened from the menu', '从菜单打开 FreeVideo 失败')}[item.where] || t('FreeVideo reported an error', 'FreeVideo 报错');
    // The script's own words go to the technical details and the report, not into the sentence the card shows.
    // A few plain facts the failing step gathered for the report (strings only, at most 8 lines of 2,000 characters). They go
    // only where the user sees them: the report form's text, Copy details and the browser console, never to the server.
    const facts = Array.isArray(item.error?.facts) ? item.error.facts.filter(row => typeof row === 'string').slice(0, 8).map(row => row.slice(0, 2000)) : null;
    return {text: where, detail: describe(item.error), error: item.error, advice: item.where === 'launch' ? 'relaunch' : 'reload', asked: item.where === 'menu',
        ...(facts?.length ? {facts} : {})};
}

function extensionProblem(problem) {
    if (!extensionUI) return null;
    // Preserve the same known engine causes as the execution/queue cards.
    // A missing error-panel module must not disable this page check itself.
    if (problem.advice !== 'blocked' && errorUI) {
        const cause = errorUI.failureAdvice(errorUI.errorText(problem.error || problem.text), filled,
            problem.error?.known_error ?? errorUI.createErrorReport(problem.error || problem.text).known_error);
        if (cause.kind !== 'unknown') return null;
    }
    const kind = problem.advice === 'blocked' ? 'blocked'
        : ['reload', 'cache', 'relaunch', 'plugin'].includes(problem.advice) ? 'unknown'
        : extensionUI.isNetworkTypeError(problem.error) ? 'network' : problem.advice;
    const options = {kind, blocked: problem.advice === 'blocked'};
    // blockedAs tells us a resource was stopped, not which extension did it.
    if (options.blocked) return extensionUI.detectBrowserExtension('', {...options, logs: []});
    const logs = extensionSeen.filter(row => Date.now() - row.at < 10000).map(row => row.text);
    return extensionUI.detectBrowserExtension(problem.error || problem.text, {...options, logs})
        || extensionUI.detectBrowserExtension(problem.error || problem.text, options);
}

const distinct = problems => problems.filter((problem, index) => problems.findIndex(other => other.text === problem.text && other.detail === problem.detail) === index);
// Opening from the launcher: once the page has taken 3 s, it says it is opening and counts the seconds,
// in the look of the workspace's own opening screen, until FreeVideo is in front or a problem is shown.
export const openingText = (s, words = filled) => {
    const m = Math.floor(s / 60), r = s % 60;
    return s < 60 ? words('Opening FreeVideo · {s} s', '正在打开 FreeVideo · {s} 秒', {s})
        : r ? words('Opening FreeVideo · {m} min {r} s', '正在打开 FreeVideo · {m} 分 {r} 秒', {m, r})
        : words('Opening FreeVideo · {m} min', '正在打开 FreeVideo · {m} 分', {m});
};
// A page in a language that has its own file (any but English and Simplified Chinese) counts in that language: i18n.js
// reads the file, and is loaded only here, so this file still imports nothing at load. The line keeps the language it
// first appears in: it waits for the file until 5 s, then counts in English (Chinese for zh-*), as the rest of the page
// would, and never changes language in place after that (OPENING_WAIT_S).
const ownLanguageFile = !!language && !/^(en|zh|zh[-_]hans)$/i.test(language);
export const OPENING_FROM_S = 3, OPENING_WAIT_S = 5;
let openingWords = filled, openingWordsAsked = false, openingWordsReady = !ownLanguageFile;
function readOpeningWords() {
    if (!ownLanguageFile || openingWordsAsked) return;
    openingWordsAsked = true;
    import(new URL('i18n.js', base).href)
        .then(i18n => { if (i18n.CATALOG) openingWords = i18n.translator(cn); })
        .catch(() => {})
        .finally(() => { openingWordsReady = true; });
}
function beginOpening() {
    readOpeningWords();
    let cover = null, timer = null, words = null;
    const tick = () => {
        const s = Math.floor(performance.now() / 1000);
        // The workspace's own opening screen already says so; never two at once.
        const own = document.querySelector('dialog.fv-workspace-opening[open]');
        // From 3 s, once the page's language is ready, or at 5 s in the fallback; the words chosen then stay.
        if (s >= OPENING_FROM_S && !own && !cover && (openingWordsReady || s >= OPENING_WAIT_S)) {
            words = openingWordsReady ? openingWords : filled;
            cover = document.createElement('div'); cover.className = 'fv-page-opening';
            cover.setAttribute('role', 'status'); cover.setAttribute('aria-live', 'polite');
            Object.assign(cover.style, {position: 'fixed', inset: '0', zIndex: '2147482000', display: 'grid', placeItems: 'center',
                boxSizing: 'border-box', padding: '24px', background: '#10151e', color: '#e6edf6', font: '16px/1.6 system-ui,sans-serif'});
            document.body.append(cover);
        }
        if (cover) { cover.hidden = !!own; cover.textContent = openingText(s, words); }
        timer = setTimeout(tick, 500);
    };
    tick();
    return {finish() { clearTimeout(timer); cover?.remove(); cover = null; }};
}
let opening = null;
let card = null, lastProblems = [];
function details(problems) {
    const cache = problems.flatMap(p => p.cache || []);
    const checks = problems.flatMap(p => p.checks || []);
    const before = retried && Array.isArray(retryRecord.before) ? retryRecord.before : [];
    return [`FreeVideo page check · ${new Date().toISOString()}`,
        `Page: ${location.origin}${location.pathname}`,
        `Browser: ${navigator.userAgent}`,
        `ComfyUI frontend: ${window.__COMFYUI_FRONTEND_VERSION__ || 'unknown'}`,
        `FreeVideo UI: ${JSON.stringify(window.FreeVideoUI || {})}`,
        `Automatic reload: ${retried ? new Date(Number(retryRecord.at)).toISOString() : retryRecord ? 'not needed' : 'unavailable (no session storage)'}`,
        '', 'Problems:', ...problems.flatMap(p => [`- ${p.text}`, ...(p.detail ? [`  error: ${p.detail}`] : []), ...(p.cover ? [`  covered by: ${p.cover}`] : []), ...(p.state ? [`  state: ${p.state}`] : []), ...(p.facts || []).map(row => `  ${row}`)]),
        ...(checks.length ? ['', 'Load check:', ...checks.map(row => `- ${row}`)] : []),
        ...(cache.length ? ['', 'Browser cache:', ...cache.map(row => `- ${row}`)] : []),
        ...(before.length ? ['', 'Browser cache before the automatic reload:', ...before.map(row => `- ${row}`)] : []),
        '', 'Errors seen while loading:', ...(seen.length ? seen.map(row => `- [${row.kind}] ${row.text}`) : ['- none'])].join('\n');
}

// "Report a problem": the feedback form with the failed checks in it. This card runs when other files
// fail to load, so it builds the address itself (no shared module) and removes places and addresses.
const ISSUE_FORM = 'https://github.com/FlashML-org/FreeVideo/issues/new';
const forgetPlaces = text => String(text)
    // Any authorization value (the engine's long_paths.AUTHORIZATION, with no scheme kept) and an email
    // address on its own, a user name in any script, come first.
    .replace(/(\b(?:proxy-)?authori[sz]ation(?:\\?['"][ \t]*[:=,]|[ \t]*[:=])[ \t]*)(?:(\\?['"])(?:(?!\2)[^\r\n])+|[^\r\n'"][^\r\n]*)/gi, '$1$2<secret>')
    .replace(/(?<![\p{L}\p{N}_.+%-])(?!git@)[\p{L}\p{N}_.+%-]+@(?!\d+x\.)[\p{L}\p{N}_-]+(?:\.[\p{L}\p{N}_-]+)*\.\p{L}{2,}(?!\p{L})/gu, '<email>')
    // A local file written as a URL (file:///C:/Users/..., file://localhost/..., %-escaped) is a place too.
    .replace(/(^|[^A-Za-z0-9_\/])file:(?:\/\/[^\/\s'"<>]*)?(?:\/+|(?=[A-Za-z]:[\\/]))[^'"<>|\r\n]*/gi, '$1<path>')
    .replace(/https?:\/\/[^\s'"<>)]+/g, '<url>')
    .replace(/\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b/g, '<address>')
    // A path right after a colon counts ("Error:C:\\Users\\...", "error:/home/..."), a URL's "://" does not.
    .replace(/(?<![A-Za-z0-9])(?:[A-Za-z]:[\\/]|\\\\|~[\\/])[^'"<>|\r\n]+/g, '<path>')
    // A path may hold spaces ("/Users/John Smith/..."): to the end of its line, a quote or ")".
    .replace(/(^|[\s('"]|:(?=\/[A-Za-z_]))\/[\w.-]+(?:\/[^'"<>|)\r\n]*)+/g, '$1<path>');
function issueAddress(problems) {
    const summary = forgetPlaces(details(problems)).split('\n').filter(line => !line.startsWith('Page:')).join('\n');
    const feedback = ['FreeVideo showed an error.', 'Where: Page check',
        `Error: ${forgetPlaces([problems[0]?.text, problems[0]?.detail].filter(Boolean).join(': ')).slice(0, 300)}`].join('\n');
    const build = text => `${ISSUE_FORM}?${new URLSearchParams({template: 'feedback.yml', title: '[Feedback] Page check',
        feedback, diagnostics: text})}`;
    let text = summary.slice(0, 2500);
    while (build(text).length > 7000 && text) text = text.slice(0, Math.floor(text.length * 0.8));
    return build(text);
}

// The automatic reload: fresh copies into the HTTP cache, then the address the
// page was opened with, before launcher.js removed its launch flag. Reported to
// the launcher only if it fails again, so its card does not flash.
async function reloadOnce(problems) {
    if (!retryRecord || retried || touched) return false;
    try {
        sessionStorage.setItem(RETRY_KEY, JSON.stringify({at: Date.now(), before: problems.flatMap(p => p.cache || [])}));
    } catch { return false; }
    await Promise.all(MODULES.map(name => fetch(new URL(name, base), {cache: 'reload'}).catch(() => null)));
    if (touched) return false;
    location.replace(performance.getEntriesByType('navigation')[0]?.name || location.href);
    return true;
}

// Curly single quotes from a Latin face where Segoe UI is missing, as theme.css does: the CJK faces after it draw
// them full width. Added from here because theme.css may be one of the files that failed.
let quoteFaces = false;
function addQuoteFaces() {
    if (quoteFaces || !globalThis.FontFace || !document.fonts) return;
    quoteFaces = true;
    for (const [weight, names] of [['100 500', ['Noto Sans Regular', 'NotoSans-Regular', 'DejaVu Sans', 'Liberation Sans']],
        ['600 900', ['Noto Sans Bold', 'NotoSans-Bold', 'DejaVu Sans Bold', 'Liberation Sans Bold']]]) {
        try { document.fonts.add(new FontFace('FreeVideo Quotes', names.map(name => `local("${name}")`).join(), {weight, unicodeRange: 'U+2018-2019'})); }
        catch { /* The card still shows in the fonts the browser has. */ }
    }
}

const dismissKey = problems => 'freevideo.health.closed:' + problems.map(p => p.text).sort().join('|');
const dismissed = problems => { try { return sessionStorage.getItem(dismissKey(problems)) === '1'; } catch { return false; } };
// The card goes; when the focus was in it, it returns to the page's main area (the view in front, or ComfyUI's
// canvas), never to the bare page where the next key would reach nothing.
function removeCard() {
    const inside = !!card?.contains(document.activeElement);
    card?.remove(); card = null;
    if (!inside) return;
    const host = window.FreeVideoShell?.overlayHost?.();
    const main = host && host !== document.body && host.isConnected ? host : document.getElementById('graph-canvas');
    if (!main) return;
    if (main.tabIndex < 0 && !main.hasAttribute('tabindex')) main.tabIndex = -1;
    main.focus({preventScroll: true});
}
function dismiss() {
    try { if (lastProblems.length) sessionStorage.setItem(dismissKey(lastProblems), '1'); } catch { /* Shown again after a reload. */ }
    removeCard();
}
// On the window in the capture phase, registered before any view opens: a view's key routing (dialog_keys) stops the
// event there, and the card's Esc must not close the view under it.
window.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || !card?.isConnected) return;
    event.preventDefault(); event.stopImmediatePropagation(); dismiss();
}, true);
// The scripts' own words (error, extension URL and line), once each, for the technical details of either card.
function rawDetails(problems) {
    const raw = problems.map(p => p.detail).filter(Boolean);
    if (!raw.length) return null;
    const pre = document.createElement('pre'); pre.textContent = [...new Set(raw)].join('\n');
    Object.assign(pre.style, {margin: '6px 0 0', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', font: '12px/1.5 ui-monospace,Consolas,monospace', color: '#a5b3c6', userSelect: 'text', webkitUserSelect: 'text'});
    return pre;
}
function show(problems, asked = false) {
    opening?.finish(); opening = null;
    lastProblems = problems;
    if (!asked && dismissed(problems)) { removeCard(); return; }
    addQuoteFaces();
    card?.remove();
    card = document.createElement('section');
    card.setAttribute('role', 'alert'); card.className = 'fv-health';
    Object.assign(card.style, {position: 'fixed', top: '16px', left: '50%', transform: 'translateX(-50%)', zIndex: '2147483000',
        width: 'min(600px, calc(100vw - 32px))', maxHeight: 'calc(100vh - 32px)', overflow: 'auto', boxSizing: 'border-box',
        padding: '18px 20px 16px', borderRadius: '12px', background: '#1a222e', color: '#e7edf7',
        border: '1px solid #5a3440', boxShadow: '0 18px 48px rgba(0,0,0,.45)',
        font: '13px/1.55 "Segoe UI","FreeVideo Quotes","Microsoft YaHei UI","Noto Sans CJK SC","Noto Sans SC",system-ui,sans-serif'});
    const title = document.createElement('div');
    const extension = problems.map(extensionProblem).find(Boolean);
    const extensionAdvice = extension && extensionUI.browserExtensionAdvice(extension, filled,
        {blocked: problems.some(p => p.advice === 'blocked')});
    // Only what the user just asked for failed (opening from the menu): the page itself loaded.
    title.textContent = extensionAdvice?.title || (problems.every(p => p.asked) ? t('FreeVideo ran into a problem', 'FreeVideo 出错了')
        : t('FreeVideo did not load completely', 'FreeVideo 没有完整加载'));
    Object.assign(title.style, {color: '#f09aa2', fontWeight: '600', fontSize: '16px', marginBottom: '8px'});
    const list = document.createElement('ul');
    Object.assign(list.style, {margin: '0 0 10px', paddingLeft: '18px'});
    for (const problem of problems) {
        const row = document.createElement('li'); row.textContent = problem.text;
        Object.assign(row.style, {margin: '2px 0', overflowWrap: 'anywhere', textWrap: 'balance'});
        list.append(row);
    }
    const advice = document.createElement('div');
    const adviceText = [...new Set(problems.filter(p => !extensionProblem(p)).map(p => ADVICE[p.advice] || ADVICE.reload))].join(' ');
    for (const [index, text] of adviceText.split('GitHub issue').entries()) {
        if (index) {
            const link = document.createElement('a');
            link.textContent = 'GitHub issue'; link.href = 'https://github.com/FlashML-org/FreeVideo/issues';
            link.target = '_blank'; link.rel = 'noopener noreferrer';
            Object.assign(link.style, {color: '#6db8fa', textDecoration: 'underline', font: 'inherit'});
            advice.append(link);
        }
        advice.append(document.createTextNode(text));
    }
    Object.assign(advice.style, {color: '#a5b3c6', marginBottom: '14px', textWrap: 'pretty'});
    const actions = document.createElement('div');
    Object.assign(actions.style, {display: 'flex', flexWrap: 'wrap', gap: '8px'});
    const action = (label, run, primary = false) => {
        const button = document.createElement('button'); button.type = 'button'; button.textContent = label; button.onclick = run;
        Object.assign(button.style, {height: '32px', padding: '0 14px', borderRadius: '8px', cursor: 'pointer', font: 'inherit',
            border: primary ? '0' : '1px solid #2a3443', background: primary ? '#6db8fa' : '#212a37', color: primary ? '#0d1520' : '#e7edf7',
            fontWeight: primary ? '600' : '400'});
        actions.append(button); return button;
    };
    action(t('Reload page', '刷新页面'), () => location.reload(), true);
    // The extension card's steps end with a reload; its copy button matches the other error cards.
    const copy = action(extensionAdvice ? t('Copy error', '复制错误') : t('Copy details', '复制详情'), async () => {
        const text = details(problems);
        try { await navigator.clipboard.writeText(text); } catch {
            const area = document.createElement('textarea'); area.value = text; document.body.append(area); area.select();
            try { document.execCommand('copy'); } catch { /* The details remain in the console. */ } area.remove();
        }
        copy.textContent = t('Copied', '已复制');
    });
    action(t('Report a problem', '提交问题'), () => window.open(issueAddress(problems), '_blank', 'noopener'));
    action(t('Close', '关闭'), dismiss);
    if (extensionAdvice) {
        const first = document.createElement('p'); first.textContent = extensionAdvice.summary;
        const choose = document.createElement('p'); choose.textContent = extensionAdvice.action;
        const technical = document.createElement('details'), label = document.createElement('summary');
        label.textContent = t('Technical details', '技术详情'); technical.append(label, list);
        const pre = rawDetails(problems); if (pre) technical.append(pre);
        technical.style.margin = '12px 0';
        // Full URLs/IDs and the blocked filename remain in technical details.
        card.append(title, first, choose, extensionUI.extensionSteps(extensionAdvice), technical, advice, actions);
    } else {
        const pre = rawDetails(problems);
        if (pre) {
            const technical = document.createElement('details'), label = document.createElement('summary');
            label.textContent = t('Technical details', '技术详情');
            technical.append(label, pre); technical.style.margin = '0 0 12px'; label.style.cursor = 'pointer'; label.style.color = '#a5b3c6';
            card.append(title, list, technical, advice, actions);
        } else card.append(title, list, advice, actions);
    }
    cardHost().append(card);
    if (typeof card.showPopover === 'function') {
        card.popover = 'manual';
        Object.assign(card.style, {right: 'auto', bottom: 'auto', margin: '0'});
        raise();
    } else place();
    keepReachable();
    consoleError.call(console, '[FreeVideo] Page check:\n' + details(problems));
}
// A modal such as an unstyled workspace sits in the top layer; a manual
// popover joins it and returns to the front whenever a dialog opens. Not in
// front of a video watched full screen: the card waits until it is left.
// The top view dialog when it is on screen (a modal makes the rest of the page inert); when that dialog is the thing
// that cannot be seen, the page itself, so the card is not hidden with it.
function cardHost() {
    const host = window.FreeVideoShell?.overlayHost?.();
    return host && host !== document.body && onScreen(host) ? host : document.body;
}
function raise() {
    if (!card?.isConnected || typeof card.showPopover !== 'function' || fullscreenOver(card)) return;
    try {
        if (card.matches(':popover-open')) card.hidePopover();
        const host = cardHost();
        if (card.parentElement !== host) host.append(card);
        card.showPopover();
    } catch { /* Shown below the dialog instead. */ }
    place();
}
// Below the top bar, never over it: its view switch and status stay in reach while the card is up.
function place() {
    if (!card) return;
    const bottoms = [...document.querySelectorAll('[data-fv-topbar], dialog[open] > .fv-header')].filter(onScreen)
        .map(bar => bar.getBoundingClientRect().bottom).filter(bottom => bottom > 0 && bottom < innerHeight / 3);
    const top = Math.round(bottoms.length ? Math.max(...bottoms) + 8 : 16);
    card.style.top = top + 'px';
    card.style.maxHeight = `calc(100vh - ${top + 16}px)`;
}
// A view that opens over the card (the creative workspace is a modal dialog) comes to the screen only after its 'open'
// changed, when the card was still put on the page: everything outside a modal is inert, so the card would show but
// take no click. While the card is up it follows the view in front, and its place below the bar.
let keeper = null;
function keepReachable() {
    if (keeper) return;
    keeper = setInterval(() => {
        if (!card?.isConnected) { clearInterval(keeper); keeper = null; return; }
        if (card.parentElement !== cardHost()) raise(); else place();
    }, 500);
}
new MutationObserver(() => raise())
    .observe(document.documentElement, {subtree: true, attributeFilter: ['open']});
for (const name of ['fullscreenchange', 'webkitfullscreenchange']) document.addEventListener(name, raise);

let sent = '', latest = null;
const comfyApi = () => comfy()?.api || window.comfyAPI?.api?.api;
function send(state, problems) {
    // Kept with diagnostic reports, so a report from this computer names the cause.
    // 'loading' tells ComfyUI this page runs FreeVideo's scripts before the check ends.
    latest = {state, problems};
    if (state === 'error' && document.hidden) return;
    const report = {state, problems: problems.map(p => p.detail ? `${p.text}: ${p.detail}` : p.text), errors: seen.map(row => `[${row.kind}] ${row.text}`),
        ready: !!window.FreeVideoUI?.ready, launch: launchVisit, view: preferredView() || '',
        agent: navigator.userAgent, frontend: String(window.__COMFYUI_FRONTEND_VERSION__ || ''), page: location.pathname,
        client: String(comfyApi()?.clientId || '')};
    // The opening times ride along; a time noted since the last report is no reason to send the same report again.
    const same = JSON.stringify(report);
    if (same === sent) return;
    sent = same;
    const body = JSON.stringify(Object.keys(openingTimes).length ? {...report, opening: {...openingTimes}} : report);
    // Through the sign-in proxy the change carries this device's proof: the rule of web/proxy_proof.js, written out here
    // because this file imports nothing at load.
    const proof = /(?:^|;\s*)freevideo_proof=([0-9a-f]{64})(?:;|$)/.exec(document.cookie || '')?.[1];
    fetch(new URL('../../api/freevideo/launcher/ui', base), {method: 'POST', headers: {'Content-Type': 'application/json', ...(proof ? {'X-FreeVideo-CSRF': proof} : {})}, body, keepalive: true})
        .catch(() => { /* An older or stopped server; the card on the page still shows the problem. */ });
}
document.addEventListener('visibilitychange', async () => {
    if (document.hidden) return;
    visibleAt = Date.now();
    if (latest?.state !== 'error') return;
    await waitForVisible();
    if (!document.hidden && latest?.state === 'error') send(latest.state, latest.problems);
});

async function check() {
    [extensionUI, errorUI] = await Promise.all([import('./browser_extension.js').catch(() => null),
        import('./error_panel.js').catch(() => null)]);
    if (launchVisit && !opening) opening = beginOpening();
    if (launchVisit) trackOpening();
    send('loading', []);
    const app = await waitFor(comfy, 60000);
    if (!app) {
        const problems = [{text: t('The page did not finish loading. Reload and try again.', '页面未能加载完成，请刷新后再试。'), detail: 'The ComfyUI page did not finish loading within a minute.', advice: 'reload'}];
        show(problems); send('error', problems); return;
    }
    // A restarted ComfyUI has not heard from this page; tell it again.
    comfyApi()?.addEventListener?.('reconnected', () => { if (latest) { sent = ''; send(latest.state, latest.problems); } });
    // freevideo.js marks itself ready in its setup; launcher.js reports once
    // the workflow is open and in front.
    await waitFor(() => window.FreeVideoUI?.ready, 10000);
    // A refresh of the launcher's tab is the launch only where launcher.js takes it so: where ComfyUI keeps no workflow
    // drafts. With drafts on, ComfyUI brings its own tabs back and launcher.js sends no report, so nothing is waited for.
    if (launchMark) {
        const drafts = await import('./workflow_drafts.js').catch(() => null);
        try { launchVisit = drafts?.workflowPersist(app) === false; } catch { launchVisit = false; }
    }
    // A slow machine's first start can take far longer to open the workflow than half a minute. A page that is ready and
    // has seen no failure of launcher.js waits as long as the opening screen may stay (OPENING_LIMIT from the page's
    // start), as the workspace check below does; otherwise half a minute, as before.
    let launched = null;
    if (launchVisit) {
        const since = Date.now();
        // launcher.js could not load (named by its file), or its setup failed (named by its extension, as ComfyUI names it).
        const launcherFailed = () => seen.some(row => /(^|[\/\s])launcher\.js\b|\bFreeVideo\.Launcher\b/.test(row.text));
        await waitFor(() => (launched = reports.find(r => r.type === 'launch'))
            || (Date.now() - since >= 30000 && (!window.FreeVideoUI?.ready || launcherFailed())),
            Math.max(30000, openingLimit() - performance.now()));
    }
    // FreeVideo is in front: the page itself now says what it is doing.
    if (window.FreeVideoUI?.ready) { opening?.finish(); opening = null; }
    // Opening the workspace waits for an animation frame.
    await sleep(1500);
    const problems = [];
    if (!window.FreeVideoUI?.ready) {
        problems.push(...await diagnoseModules());
        if (problems.length && problems.every(p => p.retry && !extensionProblem(p)) && await reloadOnce(problems)) return;
    }
    // Every file loads, so ComfyUI is most likely still working through other
    // extensions: it starts them one after another, and a slow one ahead of
    // FreeVideo's delays it. Give it the rest of the minute before naming it.
    if (!window.FreeVideoUI?.ready && !problems.length) await waitFor(() => window.FreeVideoUI?.ready, 50000);
    opening?.finish(); opening = null;
    // launcher.js has not said that the workflow opened. It may still say so later: the card then takes this back.
    const notReported = {text: t('The page did not finish loading. Reload and try again.', '页面未能加载完成，请刷新后再试。'), detail: 'The FreeVideo workflow did not open: launcher.js did not report back.', advice: 'reload'};
    const notStarted = {text: t('The page did not finish loading. Reload and try again.', '页面未能加载完成，请刷新后再试。'), detail: 'FreeVideo’s scripts loaded, but ComfyUI did not start them.', advice: 'reload'};
    if (!window.FreeVideoUI?.ready && !problems.length) {
        problems.push(notStarted);
        // A start later than that clears the card instead of leaving it up.
        const timer = setInterval(() => {
            if (!window.FreeVideoUI?.ready) return;
            clearInterval(timer);
            if (!card || !lastProblems.length || !lastProblems.every(p => p === notStarted || p.advice === 'plugin')) return;
            removeCard(); lastProblems = [];
            send('ready', []);
        }, 1000);
    }
    if (!problems.length) problems.push(...await diagnoseStyles());
    let checkStudio = false;
    if (launchVisit && !problems.length) {
        if (!launched) problems.push(notReported);
        else if (launched.error) problems.push(reportText(launched));
        else if (!studioWorkflow(app.graph)) problems.push({text: t('The interface opened another workspace; FreeVideo is in another tab.', '界面打开了另一个工作区，FreeVideo 在其他标签页中。'), detail: 'ComfyUI shows another workflow.', advice: 'relaunch'});
        else checkStudio = true;
    }
    for (const item of reports) if (item.type === 'error') problems.push(reportText(item));
    const copies = await freevideoFolders();
    if (copies.length > 1 || seen.some(row => /already registered/i.test(row.text) && /FreeVideo\./.test(row.text))) {
        const named = copies.map(name => `custom_nodes/${name}`).join(cn ? '、' : ', ');
        problems.push({text: t('FreeVideo was loaded more than once.', 'FreeVideo 被加载了多份。'), ...(copies.length > 1 ? {detail: `ComfyUI loaded FreeVideo from: ${named}`} : {}), advice: 'duplicate'});
    }
    // Later failures, such as the workspace failing to open from a node.
    listener = item => {
        if (item.type === 'launch' && !item.error && lastProblems.includes(notReported)) {
            // The workflow opened after all, later than the check waited: the card no longer says it did not.
            const rest = lastProblems.filter(problem => problem !== notReported);
            if (rest.every(problem => problem.advice === 'plugin')) { removeCard(); lastProblems = []; send('ready', []); }
            else { show(rest); send('error', rest); }
            return;
        }
        if (item.type !== 'error') return;
        // Opening from the menu is a click the user just made: its failure leads the card and shows even after an earlier card was closed.
        const asked = item.where === 'menu', fresh = reportText(item);
        const problems = distinct(asked ? [fresh, ...lastProblems] : [...lastProblems, fresh]);
        show(problems, asked); send('error', problems);
    };
    if (document.hidden && problems.length) {
        // File and extension diagnostics still run at startup. Only their
        // launcher error status waits for the page to become visible.
        const found = distinct([...problems, ...pluginErrors()]);
        show(found); send('error', found);
    }
    await waitForVisible();
    // A launch whose workspace is not in front yet may still be opening: a slow machine's first start can take far longer
    // than the launch cover stays. The page says it is opening (the launcher's opening screen) until the workspace is in
    // front, the user goes to the node view or another workflow, or the page has been open for OPENING_LIMIT; only then
    // is a workspace that is still missing named, after one more look.
    // The opening screen gives way only once the card (or the workspace) is there: never a blank moment between them.
    let waiting = null;
    if (checkStudio && studioWorkflow(app.graph) && !choseNodes() && !workspaceOpened()) {
        waiting = beginOpening();
        try {
            await waitFor(() => workspaceOpened() || choseNodes() || !studioWorkflow(app.graph), Math.max(0, openingLimit() - performance.now()));
            await waitForVisible();
        } catch (error) { waiting.finish(); throw error; }
    }
    // A view kept open but hidden still counts as opened (it did open); a switch, a held panel or a node view the user chose is not a miss.
    const missing = checkStudio && studioWorkflow(app.graph) && !choseNodes() && !inTransition() && !workspaceOpened()
        && !reports.some(item => item.type === 'error' && item.where === 'studio')
        ? {text: t('The creative workspace did not open.', '创作面板未能打开。'), advice: 'reload'} : null;
    if (missing) problems.unshift(missing);
    problems.push(...lastProblems);
    // Started while this check was waiting for the page to be in front.
    if (window.FreeVideoUI?.ready && problems.includes(notStarted)) problems.splice(problems.indexOf(notStarted), 1);
    // Reported while this check was waiting for the page to be in front.
    if (problems.includes(notReported) && reports.some(item => item.type === 'launch' && !item.error))
        problems.splice(problems.indexOf(notReported), 1);
    if (problems.length) {
        problems.push(...pluginErrors());
        show(distinct(problems)); send('error', distinct(problems));
        if (missing) withdrawWhenOpened(missing);
    } else {
        send('ready', []);
    }
    waiting?.finish();
    watchWorkspace(app).catch(error => consoleError.call(console, '[FreeVideo] Workspace check failed:', error));
}

// A second FreeVideo folder loads this file again; one check covers both.
if (!window.__freevideoHealthStarted) {
    window.__freevideoHealthStarted = true;
    install();
    // Whatever happens in the check, the opening cover never outlives it.
    check().catch(error => consoleError.call(console, '[FreeVideo] Page check failed:', error)).finally(() => { opening?.finish(); opening = null; });
}

// The top bar's machines (Lane top-bar-design.md, 11-21): this computer, connected servers, and what the status capsule
// says about them, apart from the page (tests/topbar_machines.mjs drives it). The panel draws these rows; nothing here
// reads the network. Local graphics-card setup comes from the launcher's progress file (launcher-flow.md §4).
import { t0 } from './topbar_state.js';

// The launcher writes the setup progress at least every few seconds while it works; past this the launcher has gone.
export const STALE_S = 15;
const BUSY = new Set(['downloading', 'installing']);
const gib = bytes => Math.round(bytes / 2 ** 30);
const clamp = value => Math.max(0, Math.min(100, Math.round(Number(value) || 0)));
const minutes = (seconds, t) => {
    const m = Math.max(1, Math.round((Number(seconds) || 0) / 60));
    return t('about {count} min', '约 {count} 分钟', {count: m});
};

// The setup state as the page should treat it: a busy state whose file stopped changing is "launcher closed".
export function setupState(setup, nowS = Date.now() / 1000) {
    if (!setup || typeof setup !== 'object') return {state: 'idle'};
    const state = String(setup.state || 'idle');
    if (BUSY.has(state) && Number.isFinite(setup.updated_at) && nowS - setup.updated_at > STALE_S) {
        return {...setup, state: 'failed', error: {code: 'launcher_closed'}};
    }
    return {...setup, state};
}

export function setupPercent(setup) {
    const total = Number(setup?.bytes_total) || 0;
    return total > 0 ? clamp(100 * (Number(setup.bytes_done) || 0) / total) : 0;
}

// One sentence per error code, with its numbers; never a bare "failed" (Lane §3).
export function setupErrorText(error, t = t0) {
    const code = error?.code || 'other';
    if (code === 'disk_full') {
        const need = Number(error.disk?.need) || 0, free = Number(error.disk?.free) || 0;
        return t('Disk full: needs {need} GB, {free} GB free', '硬盘空间不足：需要 {need} GB，可用 {free} GB', {need: Math.round(need / 1e9), free: Math.round(free / 1e9)});   // disk: decimal GB
    }
    if (code === 'network') return t('The network dropped; what was downloaded is kept', '网络中断，已下载的部分将保留');
    if (code === 'verify') return t('A file did not pass its check; retrying downloads that part again', '文件校验未通过，重试将重新下载该部分');
    if (code === 'launcher_closed') return t('Setup was interrupted; retrying continues the download', '准备已中断，重试将继续下载');
    if (code === 'unsupported_gpu') return t('This graphics card cannot be used to generate', '此显卡不支持生成');
    const said = String(error?.text || '').trim();
    return said ? t('Setup did not finish: {reason}', '准备未完成：{reason}', {reason: said}) : t('Setup did not finish', '准备未完成');
}

// What a machine can make, first on its second line (Lane §3): null when the engine has not said (rows stay as today).
export function capsText(caps, t = t0) {
    if (!caps) return null;
    const {video, image} = capsOf(caps);
    if (video && image) return t('Video · Image', '视频 · 图像');
    if (video) return t('Video', '视频');
    if (image) return t('Image', '图像');
    return t('No models installed', '未安装模型');
}

// How busy a machine is: running, else waiting, else idle.
export function busyText(machine = {}, t = t0) {
    const running = Number(machine.running) || 0, queued = Number(machine.queued) || 0;
    if (running) return t('Running {count}', '运行中 {count} 个', {count: running});
    if (queued) return t('Queued {count}', '排队中 {count} 个', {count: queued});
    return t('Idle', '空闲');
}

// A queued task's place (Lane §5): "2nd · starts in about 3 min"; with no estimate, the place alone.
export function queueText(position, etaS, t = t0) {
    const n = Math.max(1, Math.round(Number(position) || 1));
    const place = t('#{place} in line', '第 {place} 位', {place: n});
    if (!(Number(etaS) > 0)) return place;
    const m = Math.max(1, Math.round(Number(etaS) / 60));
    return `${place} · ${t('starts in about {count} min', '约 {count} 分钟后开始', {count: m})}`;
}

// This computer's row. local: {gpu: {name, memory_total} | null, enabled, running, setup, caps}.
// dot: on (ready or running) · busy (download, install, warm-up) · off (offline or not enabled) · warn (error).
export function localRow(local = {}, t = t0, nowS) {
    const gpu = local.gpu, name = t('This computer', '本机');
    // The title is only "This computer"; the card's name and memory lead the second line (card), cut there before the state.
    const card = gpu?.name ? `${gpu.name}${gpu.memory_total ? ` ${gib(gpu.memory_total)} GB` : ''}` : '';
    const base = card ? {id: 'local', title: name, card} : {id: 'local', title: name};
    // No usable card: no button on the row; "+ Add device" below becomes the primary button (machineSection).
    if (!gpu) return {id: 'local', title: name, sub: t('No usable graphics card', '没有可用显卡'), dot: 'off'};
    if (local.enabled) {
        // Capabilities, then how busy; no video memory or temperature on the row (Lane §3).
        const sub = [capsText(local.caps, t), busyText(local, t)].filter(Boolean).join(' · ');
        return {...base, sub, dot: 'on', expandable: true, menu: ['models', 'lora']};
    }
    const setup = setupState(local.setup, nowS);
    if (BUSY.has(setup.state)) {
        const percent = setupPercent(setup), eta = Number(setup.eta_s) > 0 ? ` · ${minutes(setup.eta_s, t)}` : '';
        return {...base, sub: t('Preparing {percent}%', '正在准备本机显卡 {percent}%', {percent}) + eta, dot: 'busy', progress: percent / 100, action: {key: 'pause', label: t('Pause', '暂停')}};
    }
    if (setup.state === 'paused') {
        return {...base, sub: t('Paused at {percent}%', '已暂停 {percent}%', {percent: setupPercent(setup)}), dot: 'off', progress: setupPercent(setup) / 100, action: {key: 'retry', label: t('Continue', '继续')}};
    }
    if (setup.state === 'failed') {
        const unsupported = setup.error?.code === 'unsupported_gpu';
        const row = {...base, sub: setupErrorText(setup.error, t), dot: 'warn', subWarn: true};
        if (!unsupported) row.action = {key: 'retry', label: t('Retry', '重试')};
        return row;
    }
    if (setup.state === 'ready' && setup.restart === 'waiting') {
        return {...base, sub: t('Downloaded; switches over when idle', '下载完成，空闲时自动切换'), dot: 'busy'};
    }
    return {...base, sub: t('Not enabled', '未启用'), dot: 'off', action: {key: 'enable', primary: true, label: t('Use this graphics card', '在本机启用显卡')}};
}

// Two-way privacy, closed by default: how many run and wait is said only for a device the list marks as the user's own
// (kind 'own'). A missing or unknown kind is treated as someone else's.
const isOwnDevice = server => server?.kind === 'own';

// A ready server's second line (Lane 11-21 §3): what it can make, its video-memory tier, then how many run and wait on
// the user's own device. With nothing known it says Ready.
function readySub(server, t) {
    const tier = Number(server.vram) > 0 ? `${gib(server.vram)} GB` : null;
    const own = isOwnDevice(server) && (Number(server.running) || Number(server.queued)) ? busyText(server, t) : null;
    return [capsText(server.caps, t), tier, own].filter(Boolean).join(' · ') || t('Ready', '就绪');
}

// When a new task would start on a server: "Idle" or "Queued · starts in about 3 min" (Lane §6); null when unknown.
export function startText(server, t = t0) {
    const eta = Number(server.start_eta_s);
    if (Number.isFinite(eta) && server.start_eta_s != null) return eta > 30 ? t('Queued · about {count} min', '排队中 · 约 {count} 分钟', {count: Math.max(1, Math.round(eta / 60))}) : t('Idle', '空闲');
    if (server.busy === false) return t('Idle', '空闲');
    return null;
}

// A server's name before the user gives one (Lane §3, pending Parker): the login address for SSH, else "Machine n".
export function serverDefaultName(server = {}, t = t0) {
    if (server.via === 'ssh' && server.address) return String(server.address);
    const n = Math.max(1, Number(server.n) || 1);
    return t('Device {number}', '设备 {number}', {number: n});
}

// A server's row. server: {id, name (the client's own name for it, kept on this computer), state:
// connecting|installing|downloading|warming|ready|lost, percent, eta_s, caps, vram, running, queued (own tasks), busy, start_eta_s}.
export function serverRow(server, t = t0) {
    const percent = clamp(server.percent);
    const eta = Number(server.eta_s) > 0 ? ` · ${minutes(server.eta_s, t)}` : '';
    const states = {
        connecting: [t('Connecting', '连接中'), 'busy'],
        installing: [t('Installing {percent}%', '正在安装 {percent}%', {percent}), 'busy', true],
        downloading: [t('Downloading models {percent}%', '下载模型 {percent}%', {percent}) + eta, 'busy', true],
        warming: [t('Warming up', '预热中'), 'busy'],
        ready: [readySub(server, t), 'on'],
        lost: [t('Connection lost', '连接中断'), 'warn'],
    };
    const [sub, dot, bar] = states[server.state] || states.connecting;
    // Rename edits the client's own name for the server, kept on this computer (Sloane 13.1, Lane §3); this computer's
    // row has no rename.
    const row = {id: `server:${server.id}`, title: server.name || serverDefaultName(server, t), sub, dot, expandable: true, menu: ['models', 'lora', 'rename', 'disconnect', 'delete']};
    if (bar) row.progress = percent / 100;
    if (server.state === 'lost') row.action = {key: 'reconnect', label: t('Reconnect', '重新连接')};
    return row;
}

// Everything the machine list shows (CEO 11-21, plan-070 "CEO 已定的方向"): this computer first, then each server; then
// "+ Add device", always; before it, only while this computer is in server mode, one line that leads to Settings.
// There is no "share" row. input: {local, servers, serverMode: {on, busy}}. A server's running/queued are this
// client's own tasks only (two-way privacy): the server never tells one client about another.
export function machineSection(input = {}, t = t0, nowS) {
    const servers = Array.isArray(input.servers) ? input.servers : [];
    const local = localRow(input.local, t, nowS);
    if (input.local?.caps) local.caps = capsOf(input.local.caps);
    const rows = [local, ...servers.map(server => ({...serverRow(server, t), ...(server.caps ? {caps: capsOf(server.caps)} : {})}))];
    // Two-way privacy (CEO 11-21): the line says only whether the card is busy, never who is connected or what waits.
    const mode = input.serverMode;
    const serverMode = !mode?.on ? null : {action: 'settings', text: mode.busy
        ? t('Server mode · graphics card running', '服务器模式 · 显卡运行中')
        : t('Server mode · graphics card idle', '服务器模式 · 显卡空闲')};
    // "+ Add device" is the primary button only when it is the one thing to do: no card here that can generate.
    const unusable = !input.local?.gpu || setupState(input.local.setup, nowS).error?.code === 'unsupported_gpu';
    return {rows, add: {label: t('Add device', '添加设备'), primary: unusable && !servers.length}, serverMode};
}

// This computer's four readings, in the panel's order and words; one that cannot be read is left out. warn: over its
// limit (video memory 95%, temperature 85 °C).
export function localReadings(state = {}, t = t0) {
    const gb = bytes => (bytes / 2 ** 30).toFixed(1), out = [];
    if (state.memory_total) out.push({text: `${gb(state.memory_used)} / ${gb(state.memory_total)} GB ${t('video memory', '显存')}`, warn: state.memory_used / state.memory_total >= 0.95});
    if (state.temperature != null) out.push({text: `${t('Temperature', '温度')} ${state.temperature} °C`, warn: state.temperature >= 85});
    if (state.utilization != null) out.push({text: `${t('Graphics card load', '显卡占用')} ${state.utilization}%`, warn: false});
    // The disk in decimal units, as every disk and download size; the video memory above in the system's binary ones.
    if (state.disk_free != null) out.push({text: `${t('Disk free', '磁盘可用')} ${GB1(state.disk_free)} GB`, warn: false});
    return out;
}

// The panel as it has always been (This computer and its readings): no other device, and no setup of the local card to
// show. Parker 11-24: someone using only this computer sees nothing new but "+ Add device".
export function plainComputer(input = {}, nowS) {
    if (input.servers?.length) return false;
    if (!input.known) return true;
    const state = setupState(input.local?.setup, nowS).state;
    // The video model still arriving (or stopped): the plain card stays, the setup is one task above it (setupTask).
    if (setupTask(input, undefined, nowS)) return true;
    return Boolean(input.local?.gpu && input.local?.enabled) && (state === 'ready' || state === 'idle') && input.local?.setup?.restart !== 'waiting';
}

const GB1 = bytes => (bytes / 1e9).toFixed(1);   // decimal, as every download and disk size

// The video model's download as one task row (approved s1-03/03b/03d): with only this computer, a card that exists and a
// setup that is moving, paused or stopped. null otherwise. `report` marks a failure the person can send to us.
export function setupTask(input = {}, t = t0, nowS) {
    const local = input.local || {};
    if (input.servers?.length || !input.known || !local.gpu) return null;
    const setup = setupState(local.setup, nowS), percent = Math.round(setupPercent(setup));
    const done = Number(setup.bytes_done) || 0, total = Number(setup.bytes_total) || 0;
    const title = t('Download video model', '下载视频模型');
    if (BUSY.has(setup.state)) {
        const eta = Number(setup.eta_s) > 0 ? ` · ${minutes(setup.eta_s, t)}` : '';
        return {state: 'busy', title, sub: total > 0 ? `${GB1(done)} / ${GB1(total)} GB` : t('Preparing', '正在准备'), figures: `${percent}%${eta}`, progress: percent / 100, action: {key: 'pause', label: t('Pause', '暂停')}};
    }
    if (setup.state === 'paused') return {state: 'paused', title, sub: t('Paused', '已暂停'), figures: `${percent}%`, progress: percent / 100, action: {key: 'retry', label: t('Continue', '继续'), primary: true}};
    if (setup.state === 'failed') {
        const code = setup.error?.code, unsupported = code === 'unsupported_gpu';
        const sub = code === 'network' ? t('Network interrupted', '网络中断') : setupErrorText(setup.error, t);
        return {state: 'failed', title, sub, figures: percent > 0 ? t('{percent}% downloaded', '已下载 {percent}%', {percent}) : '', warn: true, report: true,
            ...(unsupported ? {} : {action: {key: 'retry', label: t('Retry', '重试'), primary: true}})};
    }
    return null;
}

// What a machine can make, from the models it has (video, image); the panel marks each row with it.
export function capsOf(caps) {
    return {video: !!caps?.video, image: !!caps?.image};
}

// Machines that generate now (ready servers, the enabled local card).
export function usableMachines(input = {}) {
    const list = [];
    if (input.local?.gpu && input.local?.enabled) list.push({id: 'local', running: Number(input.local.running) || 0, queued: Number(input.local.queued) || 0});
    for (const server of input.servers || []) if (server.state === 'ready') list.push({id: `server:${server.id}`, name: server.name, server, running: Number(server.running) || 0, queued: Number(server.queued) || 0});
    return list;
}

// What the capsule says when machines decide it (Lane §2); null leaves the capsule as it is today (one machine: Ready
// or the running percentage). base: capsuleState's kind, so running work on a single machine keeps its percentage.
export function machineCapsule(input = {}, t = t0, nowS, running = 0) {
    const local = input.local || {}, servers = input.servers || [];
    const setup = setupState(local.setup, nowS);
    const count = (local.gpu && local.enabled ? 1 : 0) + servers.length;
    if (count >= 2) return {kind: 'machines', words: t('{count} devices · {running} running', '{count} 台设备 · 运行中 {running} 个', {count, running}), warn: false};
    if (count === 1) return null;
    if (local.gpu && BUSY.has(setup.state)) return {kind: 'setup', percent: setupPercent(setup), word: t('Downloading', '下载中'), warn: false};
    if (local.gpu && setup.state === 'failed') return {kind: 'setup-failed', words: t('Not finished 1', '未完成 1'), warn: true};
    if (local.gpu) return {kind: 'gpu-off', words: t('Graphics card off', '显卡未启用'), warn: false};
    return {kind: 'none', words: t('Not connected', '未连接'), warn: false};
}

const choiceRows = (machines, t) => machines.map(machine => ({
    id: machine.id,
    name: machine.id === 'local' ? t('This computer', '本机') : machine.name,
    // Only this computer and the user's own devices say how many run and wait; any other says when a new task would start.
    busy: !machine.server || isOwnDevice(machine.server) ? busyText(machine, t) : startText(machine.server, t),
}));

// The run device's choices: two or more machines that fit this request, else null and the page shows nothing new.
export function deviceChoices(input = {}, fits = () => true, t = t0) {
    const fitting = usableMachines(input).filter(machine => fits(machine.id));
    return fitting.length < 2 ? null : choiceRows(fitting, t);
}

// Where a new request goes (Lane §6.2, Parker 11-24). remembered: {id, name} of the user's last choice, or null.
// A choice that no longer fits falls back to this computer and never to another remote device: work goes to a machine
// of someone's choosing only. With this computer unavailable too, nothing is chosen for the user and Generate waits.
// Returns {id, blocked, moved, notice, choices}: `moved` when the choice became this computer (keep that as the choice,
// so the device coming back does not take over again); `choices` null when there is nothing to choose between.
export function resolveDevice(input = {}, fits = () => true, remembered = null, t = t0) {
    const fitting = usableMachines(input).filter(machine => fits(machine.id));
    const here = fitting.some(machine => machine.id === 'local'), rows = choiceRows(fitting, t);
    const answer = (id, notice = '', extra = {}) => ({id, blocked: id === null && fitting.length + (remembered ? 1 : 0) > 0, moved: false, notice,
        choices: rows.length >= 2 || (id === null && rows.length) ? rows : null, ...extra});
    if (remembered && fitting.some(machine => machine.id === remembered.id)) return answer(remembered.id);
    if (remembered) {
        const name = remembered.id === 'local' ? t('This computer', '本机') : remembered.name;
        if (here) return answer('local', t('"{name}" is not available now. This computer is selected, so you can continue.', '“{name}”当前不可用，已改选本机，可以继续生成。', {name}), {moved: true});
        return answer(null, fitting.length ? t('"{name}" is not available now. Choose another device under Run on.', '“{name}”当前不可用，请在“运行设备”中选择其他设备。', {name})
            : t('"{name}" is not available now. Generate when it is back.', '“{name}”当前不可用，请在设备恢复后生成。', {name}));
    }
    if (here) return answer('local');
    if (fitting.length === 1) return answer(fitting[0].id);   // the only device: no choice to make
    return answer(null, fitting.length ? t('Choose a device under Run on.', '请在“运行设备”中选择设备。') : '');
}

// The Generate key's second line when there is a choice of device (Parker 11-24, Iris §6.6). When name and time do not
// fit together, this computer keeps the time; any other device keeps its name, cut if it must be, with the time in the
// key's hover card. So a key without a name is always this computer: work never goes elsewhere unseen.
export function deviceKeyLine({id, name, time = ''}, together = true) {
    if (!time || together) return {name, time, hover: ''};
    return id === 'local' ? {name: '', time, hover: ''} : {name, time: '', hover: time};
}

// What the local setup route's answer leaves as the reading. An answer without a state (an engine restarting) is a read
// that got nothing: the last reading stays and the next poll asks again, so a computer with a working card never reads
// "Not connected" and never sticks. An older write than the one shown is dropped too: a lower seq, unless its time is
// later, which is a launcher that started again and counts from the beginning.
export function nextSetupReading(last, answer) {
    if (!answer || typeof answer !== 'object' || typeof answer.state !== 'string') return last;
    const older = Number(answer.seq) < Number(last?.seq) && !(Number(answer.updated_at) > Number(last?.updated_at));
    return older ? last : answer;
}

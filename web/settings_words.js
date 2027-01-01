// Settings' words and rules without the page: the language, sizes, what each installer refusal means and what to do
// next, and the pages with the old names callers still pass. No DOM, so tests/settings_words.mjs runs them in Node.
import { isChinese, pageLanguage, translator } from './i18n.js';
export const cn = isChinese();
export const t = translator(cn);
export const INSTALLED_HINT = ['Already installed. To reinstall, click Check installation first.', '已装好。要重装，请先点“检查安装”。'];
// One decimal, with the decimal sign of the page's language ("31,9" in German), as the app's i18n decimal writes it.
const POINT = (1.1).toLocaleString(pageLanguage())[1];
const tenths = n => n.toFixed(1).replace('.', POINT);
export const gib = n => Number.isFinite(n) ? tenths(n / 2 ** 30) + " GB" : "—";
// Download and disk sizes in decimal units (1 GB = 1e9 bytes), as every download size on the site (downloads
// and disks decimal, only memory in the binary units the system shows); the app's settings/sizes.ts decimalSize: GB with
// one decimal from 999.5 MB, whole MB below.
export const decimalText = n => { const b = Number.isFinite(n) && n > 0 ? n : 0;
    return b >= 999.5e6 ? tenths(b / 1e9) + " GB" : Math.round(b / 1e6) + " MB"; };
// Disk sizes with a finer unit (storage, Recently deleted), decimal as well: KB below 1 MB, MB and GB with one decimal,
// so a few-MB file does not read as "0.0 GB". The cut-offs sit where rounding would print 1000.0 MB or 1000 KB, so those
// carry to the next unit.
export const bytesText = n => !(n > 0 && n < 999.95e6) ? (Number.isFinite(n) ? tenths(n / 1e9) + " GB" : "—")
    : n >= 999.5e3 ? tenths(n / 1e6) + " MB" : Math.max(1, Math.round(n / 1e3)) + " KB";
const SPEED_TEST_FAILED = 'The speed test did not finish. Click "Test source speeds".';
const BUSY_LOCK = /using this installation\/GPU lock/;
const BUSY_TEXT = ['FreeVideo is busy with another task. Try again when it finishes. If nothing else is running, close duplicate FreeVideo instances, then try again.',
    'FreeVideo 正在处理另一个任务。请在它完成后重试。若没有其他任务在进行，请关闭重复运行的 FreeVideo 后重试。'];
// The speed-test row passes text that failureText already turned into the busy message.
export const isBusy = value => BUSY_LOCK.test(value) || value.startsWith(BUSY_TEXT[0]) || value.startsWith(BUSY_TEXT[1]);
// Setup refusals whose cause and next step are known. Repair goes where the server's sentence pointed: the launcher when it watches.
const repairStep = text => text.includes('In the FreeVideo launcher, open Settings and click Repair.')
    ? t('In the FreeVideo launcher, open Settings and click Repair.', '请在 FreeVideo 启动器的设置里点“修复”。')
    : t('Click Check installation, then Install.', '请先点“检查安装”，再点“安装”。');
// The reserve's lower limit, said the same way whether the panel or the service stopped the value.
export const atLeast = least => t('Enter at least {least} GB, or turn on Automatic optimization.', '请输入不小于 {least} GB 的数值，或打开“自动优化”。', { least });
export const WAIT_REFUSAL = /^Wait for (the installation check|the installation|a placement test|a setup task) to finish; its progress is in this panel\.$/;
// A runtime stop, not a setup refusal: the sentence replaces the traceback on screen, but the report button stays and
// sends the original text, because the guard's numbers are what the cause is read from.
const MEMORY_STOP = /MemoryError: RAM guard/;
export const reportText = (shown, original) => MEMORY_STOP.test(String(original || '')) ? String(original) : shown;
const SETUP_ERRORS = [
    // Another task holds the installation lock; any "Lock file open:" lines name the holders.
    [BUSY_LOCK, text => [t(...BUSY_TEXT), ...text.split(/\r?\n/).filter(line => line.startsWith('Lock file open:')).slice(0, 6)].join('\n')],
    [/^Choose an engine installation folder$/, () => t('Choose a FreeVideo installation folder first.', '请先选择 FreeVideo 安装位置。')],
    [/^Use a dedicated FreeVideo folder, not the folder of your works or its parent$/,
        () => t('Choose a separate folder for FreeVideo, not the program folder or the folder that contains it.',
            '请给 FreeVideo 单独选一个文件夹，不要用程序所在的文件夹或它的上一级。')],
    [/^Finish or cancel queued (?:ComfyUI )?requests before installing$/,
        () => t('Generations are running or queued. Install after they finish, or cancel them first.', '仍有生成正在进行或排队。请等待完成或先取消，再安装。')],
    [/^Finish or cancel queued (?:ComfyUI )?requests before calibrating$/,
        () => t('Generations are running or queued. Start measuring after they finish, or cancel them first.', '仍有生成正在进行或排队。请等待完成或先取消，再开始性能测量。')],
    // Another device asked (device_rights.py): the computer itself is changed there only.
    [/^Change this on the computer that runs FreeVideo\.$/, () => t('Change this on the computer that runs FreeVideo.', '请在运行 FreeVideo 的电脑上更改。')],
    [/^Wait for setup to finish$/, () => t('Installation is still running. Try again after it finishes.', '安装仍在进行，请在完成后重试。')],
    // The measurement refuses to start beside another setup task and names it; that is a
    // wait, not a fault, so it is shown as plain text without the report button.
    [WAIT_REFUSAL,
        text => {
            const names = {'the installation check': ['the installation check', '安装检查'], 'the installation': ['the installation', '安装'], 'a placement test': ['the performance measurement', '性能测量']};
            const task = names[text.match(/^Wait for (.+) to finish/)[1]] ?? ['the setup task', '安装任务'];
            return t('Wait for {task} to finish; its progress is under Models.', '请等待{task}完成，进度见“模型”。', { task: t(...task) });
        }],
    // The placement test's text encoder was stopped by the memory guard: the computer, not FreeVideo's own use, ran short.
    // The paging-file step is said only when Windows reports its commit headroom as exhausted.
    [MEMORY_STOP, text => t('The performance measurement stopped because the computer ran out of available memory. You can start it again under Performance measurement in Advanced.',
            '性能测量因电脑可用内存不足而停止，可在“高级”中的“性能测量”里重新开始。')
        + (text.includes('Windows commit headroom exhausted') ? t(' If it happens again, in Windows virtual memory settings, use a system-managed paging file on a drive with free space.',
            '仍然出现时，请在 Windows 虚拟内存设置中使用系统管理的分页文件，并确保所在磁盘有空闲空间。') : '')],
    [/^Inspect this installation again before installing$/, () => t('Click Check installation again, then Install.', '请重新点“检查安装”，再点“安装”。')],
    [/^Review the plan and accept its model\/toolkit licenses first$/, () => t('Tick the agreement to enable Install.', '勾选同意后，可点击“安装”。')],
    // Saving the reserve: the panel's own limits normally stop these first.
    [/^(Reserved VRAM|Reserved unified RAM) must be automatic or a finite number of at least ([\d.]+) GiB$/,
        text => atLeast(text.match(/at least ([\d.]+) GiB$/)[1])],
    [/^Could not save resource settings: /,
        () => t('The setting could not be saved. Check that the installation folder can be written to.', '设置未能保存，请检查安装位置是否可以写入。')],
    [/^Enter a token that begins with hf_ /, () => t('The token begins with hf_ and has only letters and digits. It can also be left empty.', '令牌应以 hf_ 开头，只含英文字母和数字；也可留空。')],
    [/^FreeVideo setup is missing\./, text => t('This folder has no finished FreeVideo installation. ', '该文件夹中没有已安装的 FreeVideo。') + repairStep(text)],
    [/^FreeVideo setup is incomplete in /, text => t('The installation in this folder is not finished. ', '该文件夹中的安装尚未完成。') + repairStep(text)
        + t(' Existing files are reused.', '已有文件会继续使用。')],
    [/^FreeVideo device configuration is missing\./, text => t('This installation has not checked the GPU yet. ', '该安装尚未检查显卡。') + repairStep(text)],
    [/^The FreeVideo installation was moved\./, text => t('This installation was moved from another folder. ', '该安装是从其他文件夹移动过来的。') + repairStep(text)],
    [/^The FreeVideo Python environment is missing\./, text => t('This installation is missing its runtime. ', '该安装缺少运行环境。') + repairStep(text)],
];
export const setupError = text => SETUP_ERRORS.find(([pattern]) => pattern.test(text))?.[1](text);
export const reportable = value => MEMORY_STOP.test(String(value || '')) && !isBusy(String(value || ''))
    || !/The installation plan changed\. Detect configuration again|MODEL_MISMATCH_REPAIR:/.test(String(value || ''))
    && setupError(String(value || '')) === undefined && !isBusy(String(value || ''));
export const failureText = value => {
    const text = String(value || ''), matches = [...text.matchAll(/MODEL_MISMATCH_REPAIR: ([^\r\n]+)/g)];
    const known = setupError(text);
    if (known !== undefined) return known;
    if (!matches.length && text.includes('The installation plan changed. Detect configuration again')) {
        const files = text.includes('A file in the installation folder changed after the review');
        return files
            ? t('Files in the installation folder changed after you confirmed, so installation stopped. Click Check installation, then Install.',
                '确认之后安装位置里的文件有变化，已停止。请先点“检查安装”，再点“安装”。')
            : t('The settings, GPU or free disk space changed after you confirmed, so installation stopped. Click Check installation, then Install.',
                '确认之后设置、显卡或磁盘空间有变化，已停止。请先点“检查安装”，再点“安装”。');
    }
    if (text === SPEED_TEST_FAILED) return t('The speed test did not finish. Click "Test again".', '测速未完成，请点击“重新测速”。');
    if (!matches.length) return text;
    const file = matches.at(-1)[1];
    return t('{file} differs from the tested version and was left unchanged. Click Check installation, then Install. After you confirm, the original is renamed and kept, and the tested version is downloaded.',
        '{file} 和测试过的版本不同，这次没有改动。请先点“检查安装”，再点“安装”，确认后原文件改名保留，再下载测试过的版本。', { file });
};

// The pages, in their groups. `icon` names settings_kit's icons.
export const SECTIONS = [
    {group: ['Models & downloads', '模型与下载'], items: [
        {id: 'models', icon: 'cube', name: ['Models', '模型']},
        {id: 'downloads', icon: 'down', name: ['Downloads', '下载']},
        {id: 'lora', icon: 'layers', name: ['LoRA', 'LoRA']}]},
    {group: ['Use', '使用'], items: [
        {id: 'generation', icon: 'film', name: ['Generation', '生成']},
        {id: 'appearance', icon: 'palette', name: ['Appearance', '外观']},
        {id: 'assistant', icon: 'auto', name: ['Assistant', '助手']},
        {id: 'storage', icon: 'disk', name: ['Storage', '存储']}]},
    {group: ['Maintenance', '维护'], items: [
        {id: 'health', icon: 'shield', name: ['Page check', '页面检查']},
        {id: 'advanced', icon: 'wrench', name: ['Advanced', '高级']},
        {id: 'about', icon: 'update', name: ['Version & updates', '版本与更新']},
        {id: 'guide', icon: 'book', name: ['Getting started', '新手指引']}]},
];
// Old section names callers pass (failure cards, the preview's "change" link, the version entry).
const ALIASES = {repair: 'models', preview: 'generation', compatibility: 'advanced', version: 'about', updates: 'about', look: 'appearance'};
export const sectionOf = name => ALIASES[name] || (SECTIONS.some(g => g.items.some(i => i.id === name)) ? name : null);


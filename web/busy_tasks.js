// What a task of this FreeVideo is doing when it holds the GPU-work lock a video needs (locking.OWN_TASKS;
// failure_details.OWN_TASK_WORDS has the same words for the launcher). The engine names the task by its key on the
// line "Held by FreeVideo itself: <keys>" under a busy failure, and in the progress while a video waits for it.
export const BUSY_TASKS = Object.freeze({
    picture: ['making an image', '生成图片'],
    prompt: ['rewriting a prompt', '改写提示词'],
    music: ['making music', '制作配乐'],
    stems: ['separating tracks', '分离音轨'],
    dubbing: ['dubbing', '配音'],
    preload: ['preloading the video model', '预加载视频模型'],
    compile: ['preparing GPU acceleration', '准备显卡加速'],
    setup: ['installing, updating or repairing', '安装、更新或修复'],
});
const OWN_HOLDER = 'Held by FreeVideo itself: ';

// The first named task on that line, or null; only the known keys count, never other text.
export function ownBusyTask(text) {
    for (const line of String(text ?? '').slice(0, 65536).split(/\r?\n/)) {
        const trimmed = line.trim();
        if (!trimmed.startsWith(OWN_HOLDER)) continue;
        const key = trimmed.slice(OWN_HOLDER.length).split(',')[0].trim();
        return Object.hasOwn(BUSY_TASKS, key) ? key : null;
    }
    return null;
}

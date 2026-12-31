// Pending cards become available by adding their bundled files and changing this data.
// target: what a card points at when it comes by itself (data-tour-id names or selectors, first one on screen wins;
// 'sound-range' is the empty picture-track stretch over a sound). Without one, its "Take me there" ids are used.
const copy = (en, zh) => ({en, zh});
const clip = name => ({mp4: `${name}.mp4`, poster: `${name}.webp`});
export const CASTLE_PROMPT = ['A white stone castle rises above the mist as the camera slowly moves closer in daylight.', '白石城堡耸立在薄雾之上，日光下镜头缓缓推近。'];
const card = (id, title, line, input, preview, tryit, extra = {}) => ({id, added: '0.4.21', title, line, input, clip: preview, tryit, ...extra});
export const FEATURE_TOUR = [
    card('text-to-video', copy('Text to video', '文字生成视频'), copy('Write a prompt and get a video.', '写一段提示词，生成一段视频。'),
        [{text: copy(...CASTLE_PROMPT)}], clip('c1-s2'), {assets: [], prompt: CASTLE_PROMPT, settings: {quality: 'High', width: 1344, height: 768, seconds: 5}}, {target: ['prompt-box']}),
    card('first-last-frame', copy('First and last frame', '首帧和尾帧'), copy('Set the opening and closing frames, and the motion in between is generated.', '给出开头和结尾，生成中间的画面。'),
        [{text: copy('First frame + last frame', '首帧 + 尾帧')}], clip('c3-s1'), {status: 'pending-assets'}, {trigger: 'media', target: ['[data-fv-guide="media"]', 'prompt-box']}),
    card('product-showcase', copy('Product showcase', '产品展示'), copy('Turn a white model and a product image into a product video.', '用白模和一张产品图，生成产品视频。'),
        [{src: 'c2-whitemodel.webp'}, {src: 'c2-product.webp'}], clip('c2g-s3'), {example: 'whitebox-product', status: 'pending-assets'}, {trigger: 'media', target: ['[data-fv-guide="media"]', 'prompt-box']}),
    card('quality-tiers', copy('Quality levels', '质量档位'), copy('Higher levels add detail and take longer.', '档位越高，画面越细，用时越长。'),
        [{text: copy('A puppy runs across the grass.', '一只小狗跑过草地。')}], clip('c4-high'), {assets: [], settings: {quality: 'High'}},
        {target: ['.fvs-console .fv-sampling-effort', '.fv-sampling-effort', 'generate-btn'], quality: ['fast', 'light', 'medium', 'high', 'max'].map((name, i) => ({...clip(`c4-${name}`), label: copy(['Fast', 'Light', 'Medium', 'High', 'Max'][i], ['极速', '轻量', '标准', '精细', '极致'][i])}))}),
    card('reference-image', copy('Reference image', '参考图'), copy('The same character stays consistent across scenes.', '换了场景，角色仍是同一个。'),
        [{src: 'fox-sheet.webp'}, {text: copy('A fox walks through a forest.', '狐狸走过森林。')}, {text: copy('A fox walks through snow.', '狐狸走过雪地。')}], clip('c5-forest-s1'),
        {assets: [{file: 'fox-sheet.webp', role: 'reference'}], prompt: ['The fox in {image1} walks through a sunlit forest.', '{image1} 中的狐狸走过洒满阳光的森林。'], settings: {}}, {target: ['[data-fv-guide="media"]', 'prompt-box'], sequence: [clip('c5-forest-s1'), clip('c5-snow-s1')]}),
    card('replace-person', copy('Replace person', '替换人物'), copy('Put the person from an image into a video.', '把视频里的人换成图中的人物。'),
        [{src: 'c10-source.webp'}, {src: 'c10-person.webp'}], clip('c10-s1'), {status: 'pending-assets'}, {trigger: 'media', added: '0.4.28', target: ['replace-person', '[data-fv-guide="media"]']}),
    card('first-video', copy('Make your first video', '做出第一条视频'), copy('Write a prompt, generate, and find the video in Creations.', '写一段提示词，生成，再到作品中找到它。'),
        [{text: copy(...CASTLE_PROMPT)}], clip('c11-s1'), {assets: [], prompt: CASTLE_PROMPT, settings: {}}, {added: '0.5.0', goto: ['prompt-box', 'generate-btn', 'works-entry']}),
    card('character', copy('Characters', '角色'), copy('Save a character once, then mention it with @ in any prompt.', '角色保存一次，之后在任意提示词中用 @ 引用。'),
        [{text: copy('@Leo walks along the shore.', '@小林 走在海边。')}], clip('c12-s1'), {status: 'pending-assets'}, {trigger: 'media', added: '0.5.0', goto: ['cast-add', 'prompt-box']}),
    card('edit-view', copy('Edit view', '剪辑视图'), copy('Arrange clips on the timeline and adjust picture, sound and speed.', '在时间线上排列片段，调整画面、声音和速度。'),
        [{src: 'c12-s1.webp'}], clip('c13-s1'), {status: 'pending-assets', view: 'editor'}, {trigger: 'editor', added: '0.5.0', goto: ['editor-timeline', 'editor-inspector'], target: ['editor-timeline']}),
    card('separate-sound', copy('Separate and replace sound', '分离与替换声音'), copy('Split the sound into dialogue, music and ambience, then replace each one.', '把声音分成人声、音乐和环境声，再分别替换。'),
        [{src: 'cb-source.webp'}], clip('cb-source'), {status: 'pending-assets', view: 'editor'},
        {trigger: 'editor', added: '0.5.0', goto: ['audio-track-button'], select: '.fv-ed-clip[data-track=a1]', sequence: [['source', 'Original', '原声'], ['dialogue', 'Dialogue', '人声'], ['music', 'Music', '音乐'], ['ambience', 'Ambience', '环境声']].map(([name, en, zh]) => ({...clip(`cb-${name}`), label: copy(en, zh)}))}),
    card('add-sound', copy('Add sound to a video', '给视频加声音'), copy('Drag a range on the sound track and add music, a voice-over or a recording.', '在声音轨上拖一段，加配乐、旁白，或录一段声音。'),
        [{src: 'ca-music-wave.webp'}], clip('ca-music'), {status: 'pending-assets', view: 'editor'},
        {trigger: 'editor', added: '0.5.0', goto: ['audio-a2-track'], sequence: [['music', 'Music', '配乐'], ['dub', 'Voice-over', '旁白'], ['record', 'Recording', '录音']].map(([name, en, zh]) => ({...clip(`ca-${name}`), wave: `ca-${name}-wave.webp`, label: copy(en, zh)}))}),
    card('narration', copy('Add a spoken line', '为一句话添加旁白'), copy('Right-click an empty spot on a sound track, choose "Narration", write a line and choose "Generate".', '在声音轨的空白处点右键，选“旁白”，写下一句话，点“生成”。'),
        [{src: 'cd-narration-wave.webp'}], clip('cd-narration'), {status: 'pending-assets', view: 'editor'},
        {trigger: 'editor', added: '0.5.0', goto: ['editor-timeline'], target: ['audio-a2-track', 'audio-a1-track'], sequence: [{...clip('cd-narration'), label: copy('Pick a voice and generate', '选音色并生成')}]}),
    card('sound-to-picture', copy('Generate video from sound', '按声音生成画面'), copy('Drag an empty range on the video track above a sound, and the picture follows it.', '在有声音的区间上方的视频轨拖出一段空白，画面随声音生成。'),
        [{src: 'cc-speech-wave.webp'}], clip('cc-speech'), {status: 'pending-assets', view: 'editor'},
        {trigger: 'editor', added: '0.5.0', goto: ['video-empty-range'], target: 'sound-range', sequence: [{...clip('cc-speech'), label: copy('Play with sound', '播放声音')}]}),
    card('segment-prompt', copy('Describe each part', '逐段描述'), copy('Each part of a longer shot has its own prompt.', '较长镜头的每一段，各有各的提示词。'),
        [{text: copy('Part 1: A fox walks through a sunlit forest.', '第 1 段：狐狸走过洒满阳光的森林。')}, {text: copy('Part 2: A fox walks through snow.', '第 2 段：狐狸走过雪地。')}], clip('c5-forest-s1'), {status: 'pending-assets', view: 'editor'},
        {trigger: 'editor', added: '0.5.0', goto: ['segment-prompt'], sequence: [['forest', 'Part 1', '第 1 段'], ['snow', 'Part 2', '第 2 段']].map(([name, en, zh]) => ({...clip(`c5-${name}-s1`), label: copy(en, zh)}))}),
    card('library-reuse', copy('Reuse settings', '复用设置'), copy('Fill the prompt, media, size, duration and seed of an earlier video back in.', '把以前一条视频的提示词、素材、尺寸、时长和种子填回来。'),
        [{text: copy(...CASTLE_PROMPT)}], clip('c1-s2'), {status: 'pending-assets'}, {added: '0.5.0', goto: ['library-reuse', 'works-entry']}),
    card('extend', copy('Extend', '接着生成'), copy('Extend from where the last clip ends.', '从上一段的结尾接着生成下一段。'),
        [{src: 'c6-s1.webp'}], clip('c6-s1'), {startClip: {file: 'c1-s2.mp4'}, view: 'editor'}, {trigger: 'editor', previewRange: [2, 8], target: ['.fv-ed-clip[data-track="v1"]']}),
    card('two-pass', copy('Second pass', '二采'), copy('The first pass sets the composition; the second adds detail. Choose "Preview first" to see a lower-resolution preview, then "Run second pass" when it looks right.', '一采定构图，二采补细节。选“先出预览”，可先看低分辨率预览，满意后点“继续二采”。'),
        [{...clip('c7-src-s1')}], clip('c7-s1'), {assets: [], prompt: ['A dark castle emerges from the mist as the camera slowly moves closer.', '深色城堡从薄雾中显现，镜头缓缓推近。'], settings: {two_pass: true}}, {target: ['pass-mode', 'generate-btn']}),
    card('edit-image', copy('Edit image', '编辑图片'), copy('Change only the selected area and keep the rest.', '只改选中的区域，其余保持不变。'),
        [{src: 'c8-original.webp'}, {text: copy('Make the sneaker red.', '把球鞋改成红色。')}], clip('c8-s1'), {status: 'pending-assets'}),
    card('autopilot', copy('Autopilot', 'AI 全自动'), copy('Describe the video, and AI writes the shots, generates, and edits them.', '说出想要的视频，AI 写分镜、生成并剪辑。'),
        [{text: copy('Make a 15-second sneaker ad.', '做一条 15 秒的球鞋广告。')}], clip('c9-s1'), {status: 'pending-assets'}, {trigger: 'autopilot', target: ['.fv-autopilot textarea']}),
];
export const tourKey = card => `tour:${card.id}:${card.added}`;
export const readyCards = (cards = FEATURE_TOUR) => cards.filter(c => c.status !== 'pending' && c.clip?.mp4 && c.clip?.poster);
const unseen = (record, c) => !record?.seen?.includes(tourKey(c));
// A trigger offers its cards in order; while the next one's files are missing it offers nothing, so a later card never stands in for it.
export const unseenCards = (record, {version, trigger, cards = FEATURE_TOUR} = {}) => {
    if (trigger) {
        const next = cards.filter(c => c.trigger === trigger && unseen(record, c));
        return next.length && readyCards(next).includes(next[0]) ? readyCards(next) : [];
    }
    return readyCards(cards).filter(c => unseen(record, c) && c.added === version);
};

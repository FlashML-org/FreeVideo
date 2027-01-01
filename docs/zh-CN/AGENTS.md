# 让 AI agent 使用 FreeVideo

> **默认开启。** 在运行 ComfyUI 的环境里（以及运行 `./freevideo agent`、`./freevideo mcp` 时）设置 `FREEVIDEO_AGENT=0` 关闭；关闭时没有 Agent 接口、令牌、命令和界面入口。

[English](../AGENTS.md)

AI agent 可以直接驱动 FreeVideo：生成镜头、把镜头串起来、查看结果、向本地视觉语言模型提问、编辑图片，并把片段拼成完整的成片。视频在你自己的显卡上生成，走的是创作面板所用的同一个 ComfyUI，agent 的请求和你的生成共用同一个队列。你发的消息和助手查看的画面，会发送给助手所用的服务。

有三种接入方式，背后是同一套接口：

| 接入方式 | 适用于 | 从这里开始 |
|---|---|---|
| MCP 服务器 | Claude Code、Claude Desktop、Cursor 等 MCP 客户端 | `./freevideo mcp --print-config` |
| HTTP 接口 | 任何程序或 agent 框架 | `GET /freevideo/agent/v1` |
| `./freevideo agent` | Shell 脚本，以及会执行命令的 agent | `./freevideo agent status` |

下文的 `./freevideo` 示例适用于 Linux x86_64。Windows 上在命令提示符
（`cmd.exe`）里用 `freevideo.cmd` 代替；自动生成的 Windows 注册命令也用于命令提示符。

Mac 和其他不适用 Linux 脚本的平台，直接使用安装自带的 Python（安装目录
`machine.json` 的 `python` 字段，通常是 `envs/unified/bin/python`；Windows 上是
`envs\unified\Scripts\python.exe`），将示例路径换成实际安装路径。这个 Python
导入的是启动器最近一次安装或更新到的 FreeVideo 版本，所以更新以后同一条命令照样能用，
不需要 `PYTHONPATH`，也不用写带版本号的源码目录：

```sh
"/path/to/FreeVideo/envs/unified/bin/python" -X utf8 -B -I -m freevideo_engine.agent.mcp --root "/path/to/FreeVideo" --print-config
"/path/to/FreeVideo/envs/unified/bin/python" -X utf8 -B -I -m freevideo_engine.agent.mcp --root "/path/to/FreeVideo"
"/path/to/FreeVideo/envs/unified/bin/python" -X utf8 -B -I -m freevideo_engine.agent.cli --root "/path/to/FreeVideo" status
```

下文命令行示例里的 `./freevideo agent`（以及 `projects`、`images`、`sessions` 前的
`./freevideo`）在 Mac 上换成
`"/path/to/FreeVideo/envs/unified/bin/python" -X utf8 -B -I -m freevideo_engine.agent.cli --root "/path/to/FreeVideo"`。
更新以后，请先启动一次 FreeVideo（这次启动会把它换到新版本），再使用这些命令。
接入页面会给出带实际安装路径的命令。

## 快速开始

把这句话给本机的 Agent（端口按实际运行地址）：

> 请连接 FreeVideo：打开 http://127.0.0.1:8188/freevideo/agent 并按说明操作。

`GET /freevideo/agent?lang=zh` 返回发现信息，其中 `connect` 地址携带相同的 `lang`，
`instructions` 引导 Agent 阅读纯文本接入说明 `/freevideo/agent/v1/connect?lang=zh`。

这两个接口都接受 `lang=zh|en`，其他值会被拒绝。不带 `lang` 时，使用启动器设置中保存的界面语言：
以 `zh` 开头算中文，其余算英文；设置读不到时用英文。页面显示过连接卡片时，不带 `lang` 的请求使用卡片当时显示的语言。
用 `?lang=zh&format=json` 可读取同一份中文说明的 JSON，`?lang=en&format=json` 则读取英文版。
命令、路径、代码示例、接口路径、字段名和错误码在两种语言中保持原样。

接入说明仅限本机访问，无需令牌。说明包含这份安装的 Claude Code 和 Codex 命令、令牌的**文件位置**
（不会包含令牌值）、HTTP 示例和当前版本可用的功能。Agent 连接后会用所选语言介绍能做什么，
举两三个你可以提出的要求，然后等待你的要求；如果你改用其他语言，它会跟随你。
刚配置的 MCP 工具通常下次会话才可用；在那之前，命令能连上本机网络的会话可以直接使用本机 HTTP。
Codex 运行命令时没有网络，连本机地址也打不开，所以要用工具：把接入说明里 `codex mcp add …` 那一行在终端
（Windows 用“命令提示符”）里运行一次，或在桌面版的“Settings → MCP servers”里添加同一条命令，再重新打开 Codex。
不需要关闭它的沙箱。有多张显卡时，接入说明、工具和 `GET /freevideo/agent/v1`（`device.graphics_cards`）
都会写明能同时生成几条视频，助手会把互不依赖的视频一起提交。
MCP 初始化也会告诉 Agent 这份安装保存的界面语言，要求用该语言回复，并在你换语言时跟随你。
无法读取本地文件或连接到本机的网页助手必须如实说明；请使用安装在这台电脑上的 AI 助手。

Agent 用令牌调用 `POST /freevideo/agent/v1/connect/hello`，提交
`{ "client": "My assistant", "via": "http" }` 报到。MCP 启动时会自动报到。
同源页面读取 `/connect/status`；经过鉴权的活动会让连接在十分钟内显示为在线。

FreeVideo 需要处于运行状态（启动器，或装有 FreeVideo 节点的 ComfyUI）。首次启动时，它会在安装目录里创建两个文件：

- `agent/token`：接口的访问令牌，只有你的账户可以读取；
- `agent/endpoint.json`：正在运行的 ComfyUI 的地址。

### Claude Code

```bash
./freevideo mcp --print-config
```

会打印出适用于这个安装的完整命令，例如：

```bash
claude mcp add --scope user freevideo -- /path/to/FreeVideo/envs/unified/bin/python -B -I -m freevideo_engine.agent.mcp --root /path/to/FreeVideo
```

FreeVideo 的 **AI 全自动** 视图不用这些命令也能接入：那里有一句话，复制后交给 agent，agent 打开其中的地址并按说明操作。

之后可以直接让 Claude Code 生成视频，或者使用自带的提示词 `/mcp__freevideo__short_drama`。同一段输出里还有适用于 Claude Desktop 和 Cursor 的 `mcpServers` 配置。

### HTTP

```bash
TOKEN=$(cat ~/FreeVideo/agent/token)
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8188/freevideo/agent/v1

curl -s -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"prompt": "integrated_multimodal_description: [Shot 1] ...", "aspect": "9:16", "seconds": 6}' \
  http://127.0.0.1:8188/freevideo/agent/v1/jobs

curl -s -H "Authorization: Bearer $TOKEN" "http://127.0.0.1:8188/freevideo/agent/v1/jobs/j0123456789ab?wait=25"
```

这个接口只回应运行 FreeVideo 的那台电脑上的程序。经局域网访问调用时返回 `403 local_only`；要从另一台电脑调用，请用 SSH 隧道：`ssh -N -L 8188:127.0.0.1:8188 you@computer`，然后在那台电脑上使用 `http://127.0.0.1:8188`。

提交和查询的回答都把任务放在 `job` 下（查询的回答同时保留顶层字段）。用同一个 ID 反复查询，直到 `job.status` 为 `succeeded`、`failed`、`cancelled` 或 `interrupted`。

### Python

```python
from freevideo_engine.agent.client import Client

fv = Client()                       # 自动找到这个安装的服务地址和令牌
job = fv.submit({'prompt': open('shot.txt').read(), 'aspect': '9:16', 'seconds': 6})
done = fv.wait(job['id'])           # 状态、进度、结果或错误
print(done['result']['video']['path'])
```

客户端只依赖 Python 标准库。

## 任务

所有耗时的操作都是任务（job）。每个任务有一个编号（`j` 加 12 位十六进制数）、一个类型 `kind`，状态依次为 `waiting → queued → running → succeeded | failed | cancelled | interrupted`。

| 类型 | 作用 | 运行在 |
|---|---|---|
| `generate`（默认） | 根据提示词生成带音频的视频，可选首帧、尾帧或参考素材 | 显卡，ComfyUI 队列 |
| `enhance` | 把任何语言的粗略想法改写成完整的 H3 提示词 | 显卡，本地 VLM |
| `vlm` | 回答关于图片或视频抽帧的问题，以文本或 JSON 返回 | 显卡，本地 VLM |
| `assemble` | 用硬切或交叉淡化把已完成的片段拼接起来 | CPU |
| `image` | 根据提示词生成图片，可选参考图 | 显卡 |

编辑项目或图片时还会提交其他类型的任务，读取和等待的方法相同：`export`、`listen`、`music`、`stems`、`finish_sound`、`voice_lines`、`voice`、`voice_say` 和 `image_edit`。

**依赖。** 一个任务可以读取另一个任务的产出：它的视频中的某一帧（`{"from_job": id, "frame": "last"}`）、整段片段，或者它增强后的提示词（`"prompt": {"from_job": id}`）；用增强后的提示词生成时，传这个引用，不要重新输入文字。这样的任务会等到前一个任务成功后再开始；如果前一个任务失败，它以 `dependency_failed` 结束。`after: [编号]` 用于单纯的先后顺序。

**显卡轮转。** 生成任务走 ComfyUI 自己的队列，和创作面板的生成排在一起。VLM 任务只在这个队列为空时才开始，生成任务也不会插到更早提交的 VLM 任务前面。所以可以一次提交全部任务，FreeVideo 会按安全的顺序执行。

**批量提交。** `POST /jobs` 传 `{"jobs": [...]}` 可以一次提交最多 10,000 个任务。每一行可以用 `"ref": "s1"` 给自己命名，后面的行在需要任务编号的地方写 `"@s1"`。整批会先全部校验，校验通过才会记录。

**多条备选。** 生成任务加上 `"takes": 3` 会用不同的种子生成三条（指定了种子时依次为 seed、seed+1、seed+2）。

**任务记录。** 任务保存在 `output/FreeVideo/.agent/jobs/`，ComfyUI 重启后仍然可查。ComfyUI 停止时还在队列里的生成任务会标为 `lost`；正在运行的 VLM 或拼接任务以 `interrupted` 失败。

**显卡。** 一条视频生成完后，模型会继续留在显存和内存里，下一条视频启动更快；别的程序需要内存时立即释放。Agent 要在两条视频之间用同一张显卡运行自己的模型时，先调用 `POST /gpu/release`（MCP 工具 `freevideo_release_gpu`）（有视频正在生成时返回 `released: false`），或在生成任务里设置 `"release_gpu_after": true`。有多张显卡时，`POST /gpu/release` 会询问每一张：没有任何一张仍被占用时，`released` 才是 `true`。`cards` 列出每张卡的结果（`index`、`uuid`、`released`、`reason`）：`busy` 表示这张卡正在生成视频，其他卡已经释放；`no_answer` 表示没有回答；`nothing_held` 表示本来就空闲。`release_gpu_after` 只释放这个任务用过的卡。

## 生成

```json
{
  "prompt": "integrated_multimodal_description: [Shot 1] ...\n\noverall_soundscape: ...\n\nnon_diegetic_music: ...",
  "aspect": "9:16",
  "seconds": 6,
  "quality": "light",
  "seed": 20261008,
  "media": {"first": {"from_job": "j0123456789ab", "frame": "last"}},
  "label": "镜头 2",
  "project": "last-train"
}
```

| 字段 | 默认值 | 说明 |
|---|---|---|
| `prompt` | 必填 | H3 提示词，或某个 `enhance` 任务的 `{"from_job": id}`；再加 `"fallback": 文字` 时，改写失败就用这段文字生成（任务带 `prompt_fallback: true`）。格式见 `GET /guide`。 |
| `width`、`height` | 1344 × 768 | 32 的倍数，256 到 16384（视频文件一边最多这么长）；这台电脑的内存够做多大，生成时才知道。其他尺寸每边取最近的 32 倍数（1000 × 560 → 992 × 544 或 992 × 576）。 |
| `aspect`、`megapixels` | 16:9、0.98 | 代替宽高，算法与创作面板完全一致。9:16 对应 768 × 1344。 |
| `seconds` | 10 | 1.625 到 7200。小于 30 秒且设备支持当前尺寸、质量时默认单次生成；能力未知按 15 秒。其余自动分成尽量少的段，长度允许时接续的每段至少 10 秒，最短 5 秒（用 `continue_from` 接续已保存的视频时，最后一段可短至 2 秒），分几段取决于这台设备单次能生成多长，各段自动接续、拼接。单次保留 24 fps、17n+5 对齐画布；多段裁到规划时长。`POST /plan` 给出准确规划。 |
| `single` | false | `true`：不论多长都单次生成，前提是这台设备能生成该尺寸和时长。 |
| `block_seconds` | | 分段生成时每段的长度，整秒，至少 5 秒。 |
| `seed` | 随机 | 任务会返回实际使用的种子。 |
| `quality` | `light` | `light` 为两遍采样 8 + 3 步，一采为一半尺寸（最快；960×544 左右、不分段的替换人物按整尺寸单遍 8 步生成，`sampling` 里写同样的数字也一样）；`medium` 为两遍采样 8 + 3 步，一采尺寸更大，细节更多；`high` 为单遍 16 步并使用步间缓存；`max` 为单遍 20 步并使用步间缓存；`fast` 为最快档，用额外的小模型采样两步，仅在 `GET /` 列出 `fast_mode` 时可用（不能预览、接续、自定 `sampling` 或分段，每种拒绝带 `reason`）。Mac 上相同。 |
| `level` | | 用户自己存的一档，填 `GET /freevideo/levels` 里的编号，代替 `quality` 和 `sampling`。`quality` 的五个词按用户改过的来；旁边再给 `sampling: {}`，就是 FreeVideo 原来的那一档。存一档用 `POST /freevideo/levels` `{name, from, changes}`，改一档用 `PATCH /freevideo/levels/{id}` `{changes}`，带请求头 `X-FreeVideo-Canvas: 1`；`changes` 里可写 `acceleration`、`first`、`second`（两遍的步数）、`size`、`cache`。换加速方式时第二遍保留：只要一遍就写 `"second": 0`。一处改动带动了其他值时，回应的 `also_changed` 里写明（`{字段: {from, to}}`），要告诉用户。 |
| `sampling` | | `{two_pass, base_steps, refine_steps}`，会覆盖 `quality`。只有 `base_steps` 为 8 时才走两遍；其他步数按该步数单遍生成，任务结果里的 `notice` 会说明。 |
| `media.first`、`media.last` | | 关键帧（图片）。只有首帧为图生视频，只有尾帧为尾帧生视频，两者都有为首尾帧生视频。 |
| `media.middle` | | 视频在首帧和尾帧之间经过的图片，每张为 `{file, at}`，`at` 以秒计，各在不同的一帧上。可以同时给 `first`、`last` 和参考素材；Mac 上需要同时有 `first` 和 `last`，且不能同时给参考素材。用 `continue_from` 接续的视频不给 `first`，`at` 从新增的第一帧算起。分段生成的视频里，`last` 用在最后一段，中间帧用在它所在时间的那一段；Mac 上这两种情况都不能给中间帧和 `last`（`reason: parts_frames`）。 |
| `media.references` | | 最多 32 个按顺序排列的图片、视频片段或音频（实验功能），可以和首帧、尾帧、中间帧同时使用（Mac 上除外）。视频片段可加 `depth: true`（只用它的深度引导前三步）、`lines: true`（只用它的轮廓）、`sound: false`（不用它的声音）或 `guide: true`（逐帧跟随，即换人；再加 `keep_source_audio: true` 时新视频保留它的声音）。图片可加 `cast: {id}`，场景加 `setting: true`、道具加 `prop: true`，表示它所属的卡片。参考视频和音频一次用到的长度等于生成的时长，最长 15 秒（模型本身的上限）：`start`（秒）指定从哪里开始取；之后剩下的不够时，起点往前移，让这一段落在文件末尾。任务结果里写明实际取了哪一段。 |
| `loras` | | `[{"name": "style.safetensors", "strength": 0.8}]`，名称来自 ComfyUI 的 `loras` 目录（`GET /` 会列出；LoRA 保存的触发词会加到提示词前，`add_trigger_words` 为 false 时不加）。强度 −100 到 100。 |
| `allow_empty_prompt` | false | 为 `true` 且 `"prompt": ""` 时不写描述也生成。 |
| `add_trigger_words` | true | 为 `false` 时提示词按原文生成。 |
| `preview` | false | 仅限两遍采样：一采（分辨率较低的视频）完成后先停下。 |
| `refine_from` | | 一个已完成的预览任务（或已保存视频的编号）：为它跑全尺寸的二采。单独使用。`{"file": …}` 指一个上传的视频，只能和 `upscale_to` 的 `"fast"` 或 `"4k"` 一起用。 |
| `upscale_to` | | 与指向已完成视频（不是预览）的 `refine_from` 一起用：按它自己的请求放大，`""` 为细节 1.5 倍，`"fast"` 为快速 1.5 倍，`"4k"` 为 4K。 |
| `force_regenerate` | false | 跳过已保存结果的缓存。 |
| `video_model` | 当前选的 | 视频模型，填 `GET /freevideo/video-models` 里的 `id`；能用的尺寸、帧率、步数和素材见它那一行。 |
| `label`、`project`、`metadata` | | 供你自己记录，随任务原样返回。 |

素材项可以是：

- `"freevideo/…/hero.png"`：ComfyUI 输入目录里的文件（`POST /media` 返回的路径）；
- 本地文件：先用 `freevideo_add_media(path)` 或 `Client.upload(path)` 上传，再使用返回的 `file`；
- `{"from_job": id, "frame": "last"}` 或 `{"library": "2026-10-08/<32 位十六进制>", "frame": 2.5}`：已生成视频的某一帧（`"first"`、`"last"` 或秒数）；省略 `frame` 时表示整段片段（用作参考素材）；
- 以上任意一种再加上 `"edit": {编辑配方}`，使用前先编辑（见下文“图片”）。

生成成功时返回：

```json
"result": {
  "video": {"file": "FreeVideo/2026-10-08/<run>/video.mp4", "url": "/freevideo/agent/v1/library/2026-10-08/<run>/file", "path": "/绝对路径/video.mp4"},
  "library_id": "2026-10-08/<run>", "width": 768, "height": 1344, "frames": 158, "seconds": 6.583,
  "seed": 20261008, "request_seconds": 125.1, "sample_seconds": 74.5, "reused": false
}
```

运行过程中，`progress` 包含 `phase`（`queued`、`encoding`、`load`、`sampling`、`decode`）、`step`（`done`/`total`）、整个请求的完成比例 `fraction`，以及 `elapsed_seconds` 和 `remaining_seconds`。

HTTP 的 `?wait=N` 等任务或影片时最多 25 秒，填得更大也按 25 秒算；等会话事件时最多只能填 25。`GET P/inbox` 最多等 600 秒；`freevideo_wait` 等任务最多 45 秒，等用户说话最多 50 秒，在 Claude Code 里两种都最多 600 秒。到时间会返回当前状态，继续等同一个编号，不要重新提交。

## 查看、提问与编辑

**查看。** `POST /media/contact-sheet {"source": {"from_job": id}, "count": 8}` 生成一张带时间标记的抽帧拼图。`POST /media/frame {"source": ..., "at": "last"}` 把一帧保存为输入图片。MCP 工具 `freevideo_look` 会把它们作为图片直接返回给模型看。

**提问。** `vlm` 任务向 FreeVideo 本地的 Qwen3-VL-4B（由 FreeToken 算子加速）询问图片或抽帧：

```json
{"kind": "vlm", "format": "json", "questions": [
  {"text": "镜头 2 是否与镜头 1 无缝衔接？请以 JSON 回答 {\"continuous\": bool, \"issues\": [string]}。",
   "images": [{"from_job": "@s1", "frame": "last", "label": "镜头 1 最后一帧"}],
   "video": {"from_job": "@s2", "frames": 4}}]}
```

回答在 `result.answers[i].text` 里，JSON 格式另有解析好的 `.json`。每个任务加载一次模型（约 4 秒），之后每个问题在较新的显卡上需要 1 到 4 秒。它需要约 10 GiB 显存和 11 GiB 可用内存，只能看图片（不能听音频），首次使用前需要在 FreeVideo 设置里安装。

**编辑。** `POST /media/edit` 无需浏览器即可编辑图片，结果保存为新的输入文件：

```json
{"source": {"from_job": "j0123456789ab", "frame": 2.5}, "target": [768, 1344], "recipe": {"operations": [
  {"op": "crop", "ratio": "video", "anchor": "top"},
  {"op": "adjust", "exposure": 10, "temperature": -15, "vignette": 30},
  {"op": "text", "text": "末班车", "anchor": "bottom", "margin": 40, "size": 96, "font": "serif", "align": "center"}]}}
```

支持的操作：`crop`、`rotate`、`flip`、`pad`、`fit`、`adjust`（13 种调整）、`overlay`（把另一张图片作为图层）、`text`、`shape` 和 `remove_text`。`GET /schema` 列出全部参数和取值范围。返回结果里还有编辑器文档 `document`，格式与 FreeVideo 图片编辑器相同，人可以在编辑器里打开它继续手动修改。任何素材项都可以用 `"edit"` 直接附带编辑配方。

**去掉烧进画面的字幕。** `{"op": "remove_text"}` 清除画面下方 40% 范围内的字幕，也可以用 `x`、`y`、`width`、`height` 指定范围，`text_height` 填文字的大致高度。只替换白色文字和描边，并用周围画面的纹理补上；范围内的其他内容保持不变，没有这类文字的范围也不会改动。768×1344 的画面约需 6 秒。适合在用某一帧做下一镜首帧或参考图之前，先把字幕清掉。图片编辑器里对应的是污点修复的“只去字幕”模式。

## 拼接

```json
{"kind": "assemble", "clips": ["@s1", "@s2", {"from_job": "@s3", "end": 5.5}],
 "transition": "crossfade", "transition_seconds": 0.4, "name": "the-last-train"}
```

片段可以是任务编号、已保存视频的编号或文件，可用 `start`/`end` 裁剪。尺寸不同的片段会按第一个片段（或指定的 `width`/`height`）加黑边适配。交叉淡化同时过渡画面和声音。结果保存在“作品”（`output/FreeVideo/<日期>/`），旁边附一个记录来源的 JSON 清单。在 8 核 CPU 上，每秒视频约需 0.4 秒拼接时间；三段 6.6 秒的片段用了 7 到 8 秒。

## 一次请求生成一部短剧

预计总用时在 `plan.estimate.seconds` 或 `progress.estimate_seconds` 里；`over_budget` 提示累计用时超过预计的 1.5 倍，或本次重拍预计用时达到 600 秒时，继续拍，不用问用户。用户问进度时，没有预计就只说明当前工作、版数与镜头数及已用时间。拍摄记录中的 `progress` 提供已完成与总版数、已选定与总镜头数、正在生成的版的进度、最终拼接进度及扣除用户暂停后的已用秒数：取消或 stale 的版不计入总数，失败和中断的版计为已完成的尝试；整片 `fraction` 优先按预计用时加权，没有完整估计时退回工作项计数，任一版或拼接缺少本机匹配历史时预计与剩余秒数为 null，未变化的简短回复仅新增 `fraction` 与 `elapsed_seconds`。

短剧工具用于由多个镜头组成、每个镜头从几版里挑选的片子。只要一段视频（不论分几段）就用一次 `generate`；达到 30 秒或超过设备单次能力时自动接续、拼接。一条视频最长 7200 秒；接着已保存的视频生成时，那条视频已有的段数算在内；要先润色想法，先用 `enhance` 再 `generate`。

默认切镜头。能切镜头的地方就切：新镜头直接用对应的参考图（人物卡、场景图）生成，不接上一段视频。只有不能切镜的长镜头、必须连贯的动作、必须连贯的声音，才接着上一段生成，而且不建议一段接一段地连续接。接着生成的每一段至少 5 秒，最后一段可短至 2 秒。一条视频最长 2 小时，段数没有更低的上限，但超过 8 段后人物和颜色越来越容易和开头不一样：能切镜头就切；用户要一镜到底时照做。续接镜头的版因整条视频的段数失败时（提交时以 `/continue_from`“a video of fewer than N parts”被拒，或 `chain_short_parts`、`chain_too_long`），原样重拍还会失败；这一镜能改成新镜头时（没有参考图，上一镜有已保存的选中版本），todo 给出 `reshoot` 和 `changes: {"continue": false}`，按它重拍会把这一镜改成从上一镜选中版本末帧开始的新镜头（剧本里这一镜改为 `continue: false`，首帧 `first` 是那一帧，后面续接它的镜头从这里重新数段）。这一镜原来的版和选中都保留；它们和新拍的版都以上一镜的那个版本为准（镜头上的 `opens_from`、新版上的 `opens_take`），上一镜改选后都变为 stale。带参考图的镜头不能这样改。

```json
{"jobs": [
  {"ref": "s1", "aspect": "9:16", "seconds": 6, "label": "站台", "prompt": "…她冲进下雨的站台…"},
  {"ref": "s2", "aspect": "9:16", "seconds": 6, "label": "列车进站",
   "media": {"first": {"from_job": "@s1", "frame": "last"}}, "prompt": "…continuing from the opening frame…"},
  {"ref": "idea", "kind": "enhance", "seconds": 6, "text": "深夜车厢，她靠窗坐着，轻声说：“再见了。”"},
  {"ref": "s3", "aspect": "9:16", "seconds": 6, "label": "车窗", "prompt": {"from_job": "@idea"}},
  {"ref": "review", "kind": "vlm", "format": "json", "questions": [
    {"text": "是否无缝衔接？JSON {\"continuous\": bool, \"issues\": [string]}",
     "images": [{"from_job": "@s1", "frame": "last"}], "video": {"from_job": "@s2", "frames": 4}}]},
  {"ref": "final", "kind": "assemble", "clips": ["@s1", "@s2", "@s3"], "transition": "crossfade", "transition_seconds": 0.4}
]}
```

FreeVideo 会先增强想法，生成镜头 1，以镜头 1 的最后一帧作为镜头 2 的首帧，用增强后的提示词生成镜头 3，检查衔接，再把三个镜头拼起来。在我们对类似一批任务（提示词完整写出）的测试中，审片结果为 `{"continuous": true, "same_character": true}`，18.9 秒的竖屏成片在 RTX PRO 6000 上于提交后约 6 分钟完成。

MCP 提示词 `short_drama` 会引导 agent 完成同样的步骤：写剧本、固定角色描述、串联镜头、审片、重新生成不理想的镜头、拼接成片。

## 剧本：导演循环

全自动制作时，由规划者（人、Claude 或 FreeToken 的 VLM）写一份结构化剧本，其余由 FreeVideo 完成：

```json
{"title": "末班车", "name": "the-last-train", "aspect": "9:16", "quality": "light",
 "style": "Live-action, cinematic, rainy night in a modern Chinese city",
 "characters": {"lin": {"name": "the young woman", "look": "in her twenties, shoulder-length black hair, a mustard-yellow raincoat", "voice": "soft, clear"}},
 "shots": [
  {"id": "platform", "seconds": 6, "framing": "vertical medium-wide shot", "action": "Lin runs in and stops under a flickering lamp.",
   "camera": "The camera tracks her, then holds still.", "lines": [{"who": "lin", "line": "还来得及吗？", "how": "says breathlessly"}],
   "sound": "Heavy rain, splashing footsteps."},
  {"id": "arrival", "seconds": 6, "continue": true, "action": "A train headlight sweeps across Lin's face; she smiles.",
   "lines": [{"who": "lin", "line": "来了。"}]},
  {"id": "window", "seconds": 6, "idea": "深夜车厢，她靠窗坐着，轻声说：“再见了。”"}],
 "review": {"min_score": 7, "retakes": 1}, "transition": "crossfade"}
```

把请求（`{"screenplay": {...}, "takes_per_shot": 2}`）存成 `film.json`。拍摄记录是持久的：每一步都由调用方决定，进度和选择都保存在服务里：

```bash
./freevideo agent drama plan film.json                      # 只预览提示词和每镜条数，不保存、不提交
./freevideo agent drama start film.json                     # 开始拍摄
./freevideo agent drama get d0123456789ab --since 1 --wait 25
./freevideo agent drama sheet d0123456789ab platform --frames 6
./freevideo agent drama choose d0123456789ab platform --take 2 --ref choose-platform
./freevideo agent drama reshoot d0123456789ab arrival --note "让她的手保持在画面里。" --takes 2 --ref fix-hands
./freevideo agent drama finish d0123456789ab --ref join-1   # 所有镜头都选定后拼接成片
./freevideo agent drama cancel d0123456789ab                # 取消未完成的条，已完成的条仍可使用
```

镜头可以原样使用一句录好的台词：在它的 `references` 里写 `{"file": "line.wav", "use": "original", "range": {"start_sample": 48000, "end_sample": 192000}}`（以文件的采样为单位；不写 `range` 就用整段）。这个镜头的时长就是所选部分的时长，`seconds` 不起作用。每个镜头最多一段录音（WAV、FLAC 或 M4A，至少 1.7 秒），镜头不能带 `continue` 或 `first`；可以同时放图片，角色卡的声音不会一起发送。所选部分超出文件末尾，或比这台电脑上一个镜头能做的更长时，`plan` 和 `start` 会拒绝，不会截短。重拍不能改这种镜头的 `seconds`。

FreeVideo 根据这些字段为每个镜头写 H3 提示词：风格、每个镜头相同的角色描述、说话人编号和 `<d>[语言]` 台词。`continue` 表示以前一镜的最后一帧作为首帧，`idea` 表示这段文字先经过 `enhance` 改写。一个 VLM 任务按各镜头自己的描述给所有镜头打分，并检查画面上有没有字幕（H3 有时会给台词配字幕；剧本没有设置 `"captions": true` 时，带字幕的一条记 3 分）。低于 `min_score` 的镜头会换种子重拍，承接它的后续镜头也一起重拍。每个镜头保留得分最高的一条；承接镜头保留由所选前一镜生成的那一条。最后把选中的各条拼接成片。MCP 工具 `freevideo_drama_plan`、`_start`、`_get`、`_sheet`、`_choose`、`_reshoot`、`_finish`、`_cancel` 执行同样的持久拍摄操作；`_list` 找到未完成的片子。`_pause` 和 `_resume` 只用于说明只有用户能暂停和继续，agent 调用会得到 `not_allowed`。拍摄的子任务属于这部片子，不能用普通的任务恢复接口单独恢复，会返回 `managed_by_production`；要再拍这一镜，用 `reshoot`。某部片子遇到错误而暂时无法推进时，看板的 `stalled` 字段会给出原因，其他片子不受影响。

### 由 FreeToken 担任导演

FreeVideo 本地的 VLM 较小（4B），适合答案明确的检查：镜头是否衔接、有没有字幕、人物外貌是否一致。写故事、评判表演更适合大模型。可行的分工如下：

1. FreeToken 的规划模型把一句话梗概写成上面格式的剧本（`freevideo_drama_plan` 返回的示例可以直接用作少样本示例）。
2. FreeVideo 执行剧本：命令行用 `./freevideo agent drama plan|start|get|sheet|choose|reshoot|finish|cancel`，MCP 用对应的 `freevideo_drama_*` 工具；Python 里的 `drama.run()` 仍可使用，但它不是持久拍摄服务。
3. FreeToken 用自己的 VLM 审看成片：每个镜头取一张 `POST /media/contact-sheet` 生成的 JPEG。需要重拍时，换种子或改写动作后重新提交该镜头。每个任务的 `metadata` 字段可以存放 FreeToken 自己的编号。

```python
from freevideo_engine.agent.client import Client
from freevideo_engine.agent import drama

fv = Client()
report = drama.run(fv, screenplay)             # 规划模型写好的剧本
for shot in report['shots']:
    sheet = fv.contact_sheet({'from_job': shot['chosen']}, count=8)
    verdict = director_review(sheet['view']['path'])   # FreeToken 的 VLM
```

所有内容都留在用户自己的电脑上，FreeToken 只需要 `agent/token` 里的令牌。

## 人物库

人物库保存人物卡和场景卡，所有片子都可以复用。拍摄之前先定演员：先查人物库，用用户点名的卡或明显匹配的卡（拿不准就用最接近的一张，并说明用了哪张）；都不合适时才新建，用户给了照片就用照片，没给就生成参考图。开拍前用一句话告诉用户谁演谁。自己建的卡保留下来，以后的片子还能用。

一张卡有 `id`（`c` 加 12 位十六进制）、`kind`（`character`、`setting` 或 `prop`）、`name`、`description`（一句英文，会写进提示词）、最多六张 `images`（`{media, label}`，label 为 `front`、`three_quarter`、`side`、`back`、`face`、`sheet` 或 `other`），可选的 `voice`（`{media, start, end}`，2 到 15 秒），以及可选的 `loras`（最多 32 项 `{name, strength, enabled}`，即这张卡的图片生成用过的图片 LoRA，强度 -100 到 100，默认 1，由卡片窗口填写和显示）。图片和声音的写法与任务的 media 相同：上传得到的 `file`、任务或已保存视频的某一帧 `frame`，MCP 和命令行还可以用本地 `path`。服务会把它们复制到自己的输入目录，返回 `{file, url}`；卡里不会出现本机路径。

```bash
./freevideo agent cast list --q lin
./freevideo agent cast create --name "Lin" --description "A woman in her twenties with shoulder-length black hair and a mustard-yellow raincoat." --images '[{"media": {"path": "/photos/lin.jpg"}, "label": "front"}]' --ref cast-lin
./freevideo agent cast update c0123456789ab --revision 2 --description "..." --ref lin-2
./freevideo agent cast delete c0123456789ab --revision 3
./freevideo agent cast generate c0123456789ab --face true
```

`origin`（`user`、`agent` 或 `builtin`）、`made_for`、`used_by`、`by`、`revision` 和 `edited_by_user` 由服务填写，请求里带上会被拒绝。每次修改都要带上读到的版本号（`revision` 或 `If-Match`）；版本不一致返回 `stale_revision`，`error.card` 是当前的卡，在它上面重做修改再发。用户改过的字段（`edited_by_user` 里的 name、description、images、voice）agent 不能改，会返回 `changed_by_user`，保留用户的版本。agent 只能删除自己建的、用户没改过、也没有未完成的片子在用的卡；否则返回 `not_allowed` 或 `card_in_use`，这时保留这张卡并说明。删除的卡移到 `<任务目录>/cast/.deleted/`，输入文件保留。写操作接受 `ref` 或 `Idempotency-Key`。列表返回 `{cards, total}`，每行带一个 `thumbnail` 引用，可按 `q`、`kind`、`origin`、`production` 过滤。MCP 工具 `freevideo_cast_create`、`_list`、`_get`、`_update`、`_delete`、`_generate` 执行同样的操作。创作面板的人物库页面走 `/freevideo/agent/cast...`，需要页面会话，代表用户操作。

`POST P/cast/{id}/generate` 为没有用户图片的卡生成参考图。它提交一个普通的生成任务（同样排队，可用 `POST P/jobs/{id}/cancel` 取消）：人物站在纯色背景前，从正面慢慢转到背面；`face: true` 再加一段面部近景。返回 `{job, jobs, card}`，卡上显示 `generating: {job, face_job, replace, at, by}`；生成期间再调用返回 `already_generating`，`error.job` 是正在跑的任务。任务结束后，卡上加入转身每一段里最清楚的一帧（跳过糊帧和开头结尾），标为 `front`、`three_quarter`、`side`、`back`，带 `label_guess: true`（面部近景标 `face`），每张记 `from_job`，版本号加一；`generated` 记下任务、种子和提示词版本，每次调用换新种子。新图默认填空位；`replace: true` 时替换不是用户加的图。人物卡按描述判断画人物还是动物；用户说了画哪一种，就带上 `subject: "person"` 或 `subject: "animal"`（只对这次的图有效）。任务进行中用户改了图，或者用户改过图的卡由 agent 发起生成，新图放进 `candidates`（最多六张），用 `PATCH` 挪进 `images`。失败或取消时卡上记 `generate_error`（片子读不了是 `clip_unreadable`，片子里没有清楚的帧是 `no_sharp_frame`），原有的图不变。

拍摄时在剧本里写 `characters.<key>.card` 引用人物卡。每一版提交的那一刻才读卡，所以改卡之后提交的版和重拍都用新的图和声音，已经提交的版不变。不接续上一镜的镜头，每个出场人物在所有显卡档都带两张图：一张各视角的拼图，再加一张正脸特写（没有正脸用正面图），声音每镜最多三段：写了台词的镜头只带说话的人的，没写台词的带在场所有人的。拼图是标为 `sheet` 的图；卡里没有拼图而有至少两张其他图时，服务用这些图拼一张，和新建人物对话框的拼图一样：一行四格，浅灰底，第一格是脸部特写、宽约其余各格的 1.4 倍，后面依次是正面、侧面、背面，不带文字，3478×1398（四分之三或其他图只在这四种缺一时才补进空格）；图不足两张，或拼图做不出来时，只带正脸（没有就用正面图）。`cast_pictures_each` 是镜头里每人最多带的张数。接续上一镜时带同样的图，也带说话的人的录音；没人说话时，或在 Mac 上有几个人说话时，声音接着上一镜。提示词前加 `subject_definitions`，写明 `<Subject N>` 和它的 `<Picture …>`、`<Audio …>`。带不下所有人时，台词多的人优先。`POST P/drama/plan` 返回每镜的 `cast`、`references` 和 `cast_reference`：`cards`；`partial`（`cast_omitted` 里的人没带上，或 `cast_voice_omitted` 里的人只带了图、没带上声音）；`missing`（卡已删除，`cast_missing` 里的人按文字拍）；`inherited`（接续镜沿用上一镜的画面，不带参考）；`own`（镜头自己写了 `first` 或 `references`）。`cast_voice_shared` 列出同一镜里说话、又都有录音的人（两人或以上，镜头内部切几次都算同一镜）：一条视频里只有一个人用录音时才可靠，请拆成几镜。看板每镜显示同样的信息，每一版的 `cast` 是 `{卡: 版本号}`。人物库里没有的卡在 plan 时报错。

## 剪辑工程

工程与剪辑页面共用时间线和保存规则。`GET P/projects` 列出工程；先
`GET P/projects/{id}` 读取 `revision` 和 clip id，再把版本号与 1–500 个操作一起发到
`POST P/projects/{id}/operations`：整批成功只保存一次，失败则不改工程。
位置是 24 fps 的整数帧（0–10,000,000）；`move.frames` 是可负的相对位移。
插入素材用 `work:<day>/<32hex>`、`generated:<相对路径.mp4>` 或 `import:<id>`；
省略 `insert.at` 就接在末尾。遇到 `409 project_changed`，以 `error.project` 和
`error.current_revision` 重算操作，再用新请求发送；`clip_busy` 要等生成结束再编辑。

`POST P/projects` 创建有效的剪辑记录（`id: null`、`revision: 0`）；
`PUT P/projects/{id}` 用刚读到的 id 和 revision 替换整个工程。
所有写操作接受 `ref` 或 `Idempotency-Key`，同一个 key 只重发完全相同的请求。
读取结果中的 `video`、`audio`、`thumbnail` 地址下载时要带同一个 Agent 令牌
（`GET P/editor/sources/content?key=...&file=preview|thumbnail`，支持字节 Range）。
返回的 `path`（如有）是输出目录下的相对路径。

`POST P/projects/{id}/generate` 像页面的“生成”一样生成新的画面和声音。发送
`revision`、`text` 和 `target`：`{clip_ids}` 重新生成这些片段，`{start, frames, parts?}`
填满一段范围，并接着前面的画面。各段会立即保存为待生成片段（回复里的 `clip_ids`），
不论页面是否打开，都随返回的任务完成逐段填入；`settings.seed` 让第 *i* 段使用 seed + *i*。
`POST P/projects/{id}/export` 把读到的已保存版本渲染成 MP4，存入已保存视频；等返回的
任务结束后读取其 `result.video`。之后若工程又被保存，导出以 `project_changed` 失败。
`POST P/projects/{id}/listen` 听时间线上的声音来做字幕：`mode: "transcribe"` 写下所说的话，
`mode: "align"` 为你给出的 `lines` 标注时间。发送读到的 `revision`，等返回的任务结束后读取
`result.lines`（每条带 `start` 与 `end` 帧）；任务不保存任何内容。用 `subtitles` 操作
`{cues: [{start, frames, text}], replace?}` 把它们加入字幕轨，作为一步撤销。没有语音模型时任务以
`no_speech_model` 失败，请自行写出字幕行。

MCP 工具：`freevideo_projects`、`freevideo_project_read`、`freevideo_project_create`、
`freevideo_project_write`、`freevideo_editor_operations`、`freevideo_project_generate`、
`freevideo_export`、`freevideo_project_listen`。命令行：

```sh
./freevideo projects list
./freevideo projects get e-0123456789abcdef0123456789abcdef
./freevideo projects create project-request.json --ref project-1
./freevideo projects write e-0123456789abcdef0123456789abcdef project-request.json
./freevideo projects operations e-0123456789abcdef0123456789abcdef --revision 2 --operations-file edits.json --ref edit-1
./freevideo projects generate e-0123456789abcdef0123456789abcdef --revision 3 --text 'Rain on the window' --target '{"start":0,"frames":240}'
./freevideo projects export e-0123456789abcdef0123456789abcdef --revision 4
```

`edits.json` 是操作数组，也可用 `--operations '[{"op":"remove_gaps"}]'`。
`./freevideo agent projects ...` 使用相同命令和 schema。

## 带自己的画面进来

Agent 在自己的电脑上用 ffmpeg、Canvas 等代码渲染完整片段，导入后插到指定帧，
配字幕、音轨，再导出。叠加效果先在 Agent 一侧烘焙进画面；FreeVideo 接收成品视频
或音频，不运行你的渲染代码。时间线只有一条视频轨，不新增叠加轨或混合模式。

如果要加工已生成的镜头，先通过认证 URL 下载：

```python
from pathlib import Path
from freevideo_engine.agent.client import Client

fv = Client()
shot = fv.wait('j0123456789ab')  # 换成你的生成任务编号。
fv.download(shot['result']['video'], Path('generated.mp4'))
```

也可以读 `GET P/projects/{id}`，取 `sources[key].video` 或 `.audio`，用
`fv.download({'url': url}, Path('generated.mp4'))` 下载。URL 相对服务器根地址，
不是 API 前缀。直接 HTTP 下载要带同一个 `Authorization: Bearer <令牌>`，支持
字节 Range。不要把服务器磁盘路径当成 Agent 本机文件路径。

下载后在本机渲染自己的内容。下面的 ffmpeg 示例把下载的镜头整理成 1280×720
完整片段，对应同尺寸项目；你的渲染步骤放在最终编码之前。这里只说明格式，不教具体特效：

```sh
ffmpeg -i generated.mp4 \
  -vf 'fps=24,scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,setsar=1' \
  -c:v libx264 -pix_fmt yuv420p -c:a aac -ar 32000 -ac 2 rendered.mp4
./freevideo agent imports add rendered.mp4 --ref rendered-shot-1
./freevideo agent imports list
```

MCP 对应 `freevideo_import_media({path, ref?})` 和 `freevideo_imports({})`。
HTTP 用 `POST P/imports`：JSON `{name, data_base64, ref?}`，或 multipart 的一个
`file` 部分，后面可加一个 `ref` 部分。MCP/CLI 读取客户端文件并传内容，HTTP 不接收
`{path}`。令牌和网络范围与 `/media` 一致。文件大小和时长不限，磁盘放得下即可；
整个 JSON 请求体最多 96 MiB，较大的内容用 multipart；视频单帧最多 2.68 亿像素。图片不能作为时间线导入素材。

创建返回 HTTP 201 和 `{import: {id, source: "import:<id>", state, fraction, ...}}`。
像页面一样约每两秒读一次 `GET P/imports`，在 `items` 中按 `id` 找到这一项。
`preparing` 时等待，`ready` 后才能 insert；`failed` 为终态，查看 `reason`（例如
`unreadable`），修复文件后换新 ref。就绪项带认证的 `preview`、`thumbnail` URL。
相同 `X-FreeVideo-Client` 下用相同 `ref` 或 `Idempotency-Key` 重传相同文件名和内容，
返回 HTTP 200、原编号和当前状态，重启后也可重试；内容变了返回 409
`idempotency_conflict`。头和正文都带键时必须相同。导入幂等键按导入操作和客户端隔离。

项目按 24 fps 的整数帧计时，`秒数 = 帧数 / 24`，所以 `at: 48` 是两秒处。
建议按项目的偶数像素尺寸渲染。页面导入会校正方向，按时间戳丢帧或补帧，生成 24 fps
H.264 预览；预览最长边不超过 1920，小素材不放大，宽高取偶数。时间线长度以转换后
返回的 `frames` 为准，不用输入素材的帧数直接换算。音频预览为
32 kHz 双声道 AAC。记录保留原始正向尺寸，另列 `preview_width`、`preview_height`。
上传本身不会改变项目；插入时默认 `size_mode: "first"` 会跟随第一个实际视频来源的
原始尺寸（在编辑器 8192 像素上限内），后续视频适配已有画布。创建或写回项目时设
`size_mode: "fixed"` 才能让第一个片段也保持你指定的尺寸。
插入默认 **cover**（铺满并裁切），可在页面改为 `contain`，
或在写回整个工程时把视频片段的 `fit` 设为 `"contain"`。导出按项目输出尺寸、帧率读取保留的原文件，原文件缺失时才回退到预览，
因此预览尺寸和采样率不是成片质量上限；标准导出的音频是 48 kHz 双声道。

下面的 Python 流程等待导入就绪，在第 48 帧插入、加字幕并导出：

```python
import time

item = fv.import_media('rendered.mp4', ref='rendered-shot-1')['import']
while item['state'] == 'preparing':
    time.sleep(2)
    item = next(row for row in fv.get('/imports')['items'] if row['id'] == item['id'])
if item['state'] != 'ready':
    raise RuntimeError(item['reason'])
project = fv.post('/projects', {'project': {
    'name': 'Own footage', 'width': 1280, 'height': 720, 'size_mode': 'fixed'}})['project']
path = '/projects/' + project['id']
project = fv.post(path + '/operations', {'revision': project['revision'], 'operations': [
    {'op': 'insert', 'source': item['source'], 'at': 48},
    {'op': 'subtitles', 'cues': [{'start': 48, 'frames': min(48, item['frames']),
                               'text': 'Your caption'}]}
]})['project']
# 视频声音会作为关联音轨插入。另配音轨时，再导入音频文件，在后续一批操作里
# 把它的 import:<id> 插到指定帧即可。
job = fv.post(path + '/export', {'revision': project['revision']})['job']
finished = fv.wait(job['id'])
fv.download(finished['result']['video'], Path('final.mp4'))
```

编辑已有工程时，先读最新 revision 再发送操作。这条流程让素材进入与页面共享的剪辑
时间线；`/media` 仍用于生成参考和 `assemble` 的输入文件上传。

## 图片编辑

图片会话直接运行图片编辑页面自己的命令。`POST P/images` 传一个输入文件 `source`（以及它所属视频的
`target: [宽, 高]`）即打开一个会话；会话保存一份自己的图片副本。`GET P/images/{id}` 返回文档（图层）、
当前选区、`revision` 以及可撤销、可重做的步数。带上这个 revision，把 1–500 个操作发到
`POST P/images/{id}/operations`：整批保存一次，或者什么都不改；每个新图层的 ID 在
`results[i].new_layer_ids` 里。坐标是文档像素，与图层 `cx`/`cy` 和选区相同：以旋转、翻转之前的图片为准，
左上角为 `0,0`；画笔的点和大小是图层的比例。修补图片要在图片自己的图层上用修复或仿制，锁定的也一样：
每一笔都是这个图层的一步，`undo` 可以撤掉，原文件不会改变。新建的绘画图层是空的，在上面修复或仿制没有可取的内容。
锁定的原图还可以模糊、擦除、填充，但不能删除或移动，画笔内容放在它上方的绘画图层里。遇到 `409 image_changed` 时，按 `error.image`
重新计算。`undo`、`redo`、`reset` 与页面上的一致。

`PUT P/images/{id}` 替换整个文档。`POST P/images/{id}/render` 把读到的 revision 渲染成 PNG 输入文件；
等返回的任务完成后，把它的 `result.file` 当作图片来源（关键帧或参考图）使用。

MCP 工具：`freevideo_image_create`、`freevideo_image_read`、`freevideo_image_write`、
`freevideo_image_operations`、`freevideo_image_render`。命令行：

```sh
./freevideo images create --source uploads/photo.png --target '[1280,720]'
./freevideo images get i-0123456789abcdef0123456789abcdef
./freevideo images operations i-0123456789abcdef0123456789abcdef --revision 1 --operations-file edits.json
./freevideo images render i-0123456789abcdef0123456789abcdef --revision 2
```

## 作品会话

作品会话是用户和 Agent 共享、保存的工作对话：留言、计划、服务端步骤和确认回答按顺序记录。
用 `POST P/sessions {"title":"我的短片"}` 新建；给 `POST P/sessions/{id}/events` 发送
`{"type":"message","text":"我先写两镜头的计划。"}` 即写一句话。通过
`GET P/sessions/{id}/events?after=0&wait=25` 等新留言，把 `after` 推进到最后收到的事件序号。
同一地址支持 SSE，带 `Accept: text/event-stream`，重连时带 `Last-Event-ID`。
只有页面用户能停止、继续会话；收到 `stopped_by_user` 后等用户继续这条会话。

你的每个写操作都会作为一个步骤记进你最近的会话，用户能看到你在做什么；还没有会话时，写操作会新开一条。
要指定别的会话，带 `X-FreeVideo-Session: <id>` 头（MCP 用 `session` 参数）。
自你上次调用以来用户给你留了话，下一个 JSON 回应会带 `inbox`，里面是这些留言；先读再继续。
`GET P/inbox?wait=50`（MCP 用不带 `id` 的 `freevideo_wait`）等用户说话，最长等到给定的秒数：HTTP 最多 600 秒，`freevideo_wait` 最多 50 秒（Claude Code 里 600 秒）；回应里总有你的 `session`
（还没有会话时会新开一条），`"again": true` 表示暂时没有新消息，再调一次。

用户在 FreeVideo 的 **AI 全自动** 视图里和已接入的 Agent 对话，用的是 Agent 最近的那条会话。
接入后先在那里用一句话介绍自己，然后一直等收件：收到话就去做，做完把回复作为留言发到同一条会话，再接着等。
这期间你提交的任务会连同进度和成片出现在对话里。没有新消息（`"again": true`）不是结束：接着再等，用户还可能说话时不要结束这一轮回复。用命令行工具时，每次等待单独发一条命令，超时设到 60 秒以上，返回后接着发下一条。

默认什么都不用等用户同意：直接开始，一直做到用户要的全部完成。用户可以在 FreeVideo 里打开“开拍前先询问”和“重拍耗时较长时先询问”
（`GET P/confirmations` 可以看到打开了哪些）。只有打开后，这样的调用才不改动任何东西，返回 409 `needs_confirmation`，
`details` 里是确认的 ID，问题会出现在会话里。用不带 `id` 的 `freevideo_wait` 等用户回答，
同意后原样再发同一个调用（`ref` 可以换）。收到 `declined_by_user` 时不要再发，用一句话说明没有开始，等用户的下一条消息。

MCP：`freevideo_session_create`、`freevideo_sessions`、`freevideo_session_events`、
`freevideo_session_post`（留言或计划）。命令行：

```sh
./freevideo sessions create --title '我的短片'
./freevideo sessions post s0123456789ab --message '我先写两镜头的计划。'
./freevideo sessions post s0123456789ab --plan-file plan.json
./freevideo sessions events s0123456789ab --after 2 --wait 25
```

## 写提示词

`GET /guide`（MCP：`freevideo_prompt_guide`）返回完整规则和示例。要点如下：

- 英文段落 `integrated_multimodal_description`、`overall_soundscape`、`non_diegetic_music`（参考模式有六段），每段写成 `名称: 内容`，段与段之间空一行。
- `[Shot 1]` 开头写风格和构图；之后的切镜写成 `[Shot 2] At 00:03.500, the camera cuts to …`。
- 台词：`The woman (S1) says: <d>[Chinese] 还来得及吗？</d>`。不要把台词写在普通引号里，引号中的文字会被画到画面上。H3 有时会给台词配字幕。不要写 “No subtitles” 这类句子，实测中文台词写了反而更容易出现；成片后看一眼，有字幕就换种子重拍。
- 只靠文字无法让同一张脸在切镜后保持一致。换场景时，从角色的图片开始（例如编辑过的前一镜头画面，或一张参考图）。

## 其他接口

都在 `/freevideo/agent/v1` 下，需要 `Authorization: Bearer <令牌>`：

| 方法与路径 | 用途 |
|---|---|
| `GET /` | 就绪状态、限制、画质档位、画幅、LoRA、本地 VLM、队列 |
| `GET /guide`、`GET /schema`、`GET /openapi.json` | 提示词指南、JSON Schema、OpenAPI 3.1 |
| `POST /plan` | 校验任务，给出帧数、采样轮次、提醒和基于本机历史的耗时预估 |
| `POST /jobs`、`GET /jobs`、`GET /jobs/{id}?wait=N` | 提交、列出、读取（最多等待 N ≤ 25 秒） |
| `GET /jobs/{id}/events` | 服务器推送事件，直到任务结束 |
| `POST /jobs/{id}/cancel` | 移出队列，或停止运行 |
| `POST /media` | 添加文件：multipart 的 `file`、或 JSON `{name, data_base64}`；MCP 和命令行可以给本地路径，由它们读取后上传 |
| `POST /media/inspect`、`/media/frame`、`/media/contact-sheet`、`/media/edit` | 素材工具 |
| `GET /library`、`GET /library/{date}/{run}` | 已保存的视频，包括提示词、种子和生成它的 agent 任务 |
| `GET /queue` | ComfyUI 队列和进行中的 agent 任务 |

错误格式为 `{"error": {"code", "message", ...}}`。请求无效时返回 422，并附 `details: [{"path": "/media/first/frame", "message": ...}]`，指出具体是哪个字段。

## 在创作面板里

agent 任务运行时以及结束后 30 分钟内，创作面板顶部会显示 **Agent**。列表里可以看到每个任务的进度，也可以停止任务或打开它生成的视频。生成的视频同样出现在“作品”里。每个保存的视频都嵌入了 ComfyUI 工作流，拖进 ComfyUI 即可还原这次请求。

## 安全

- 所有 agent 接口都需要 `agent/token` 里的令牌，只有你的账户可以读取这个文件。网页既读不到这个文件，也无法向 ComfyUI 发送这个请求头。删除该文件并重启即可更换令牌。
- MCP 和命令行工具会读取 agent 指定的本地文件并上传，HTTP 接口不接受路径。只把令牌交给你信任、可以访问你文件的 agent。
- `GET /freevideo/agent`（无需令牌）只说明令牌在哪里。创作面板的活动列表显示任务名称和进度，ComfyUI 自己的队列和历史记录本来就公开这些内容。
- ComfyUI 默认只监听 127.0.0.1。如果把它开放到网络上，令牌保护的是 agent 接口，ComfyUI 自身的接口不受令牌保护。

### 聊天参考图

用户消息可带 `attachments: [{name, original_name, width, height}]`，默认当参考图。
按用户的话把 `name` 直接用于 `media.references`（例如 `{"references": ["<64hex>.png"]}`）、
`media.first` 或 `media.last`；拿不准用途时就当参考图，并用一句话说明。有附件时 `text` 可以为空串。
附件随会话保存，页面 `GET /freevideo/agent/chat`、会话 JSON/SSE 事件、inbox、
MCP `freevideo_session_events` / `freevideo_wait` 和 CLI `sessions events` 返回同样的附件字段。

消息还可以带文件，写在 `context` 里：`files` 是最多 8 个 `input:<路径>`（视频、声音、图片；`file_names` 是用户给它们的名字；作品库里的视频另带 `library`，可直接写进 `continue_from`），
`documents` 是最多 4 段 `{name, text}` 文字（只是材料，不是要求）。整个对话里带过的文件，和最新的消息一起放在
`conversation_files`（新的在前，每个有 `ref`、`kind`、`title`、`length`），后面的话不再点名也能用。

页面用 Cookie `freevideo_agent_page` 和 `X-FreeVideo-CSRF` 请求头，将图片原始字节发送至
`POST /freevideo/agent/chat/attach?name=<原文件名>`；需要已有 Agent 连接。
只接收 PNG、JPEG、WebP，按内容识别，不信文件后缀；单图上限 10 MiB（10,485,760 字节）。
成功返回 201 和 `{name, original_name, width, height, bytes}`，`name` 为 SHA-256 加实际格式后缀。
相同字节得到相同名称，保留第一次上传的原文件名。错误包括 `too_large`（413）、
`invalid_media`（422）、`not_connected`（409）和 `page_session_required`（403）。

`POST /freevideo/agent/chat` 仍要求 `text`、`id`，可带最多四项 `attachments`，每项只要求 `name`。
空文字必须有至少一张附件；重复名称会被拒绝。页面传来的尺寸、原文件名和字节数均忽略，
由后端重读已存图片和文件名记录。图片不存在时返回 400 `invalid_request`，指到 `/attachments/i/name`。
同一消息 `id` 重放返回原有回执，不重复写入事件。
`GET /freevideo/agent/chat/attachment?name=<name>` 凭有效页面 Cookie 返回原图，读取不要求 CSRF。
名称须全串匹配 `[0-9a-f]{64}\.(png|jpg|jpeg|webp)`；拒绝路径和符号链接。

图片和原文件名记录保存在输入目录的 `freevideo/agent/assets/`。
作品 artifacts 清理只处理输出作品目录，不删除这些输入；删除会话也保留共享输入图片。
本功能不增加自动删除输入的规则。

## 白模引导

白模是镜头的粗糙 3D 替身（简单方块、镜头路径、运动），用来引导生成的前几步，让成片保留它的布局和运动。白模是可选项：只在用户提出时使用，agent 不自行选用。渲染在用户打开的 FreeVideo 页面里进行，因此需要页面处于打开状态（见 `GET P/capabilities` 的 `whitebox.page_open`）；Mac 引擎同样支持。

按 `GET P/guide` 里 `whitebox_scene_prompt` 的提示写一个 ES 模块：`build(THREE)` 返回 `{scene, camera, update(t)}`，`t` 从 0 到这个镜头的秒数（`seconds`，1 到 15，不写为 5），至多 80 个网格。`POST P/whitebox`（`{code, summary?, seconds?}`）返回 ID；轮询 `GET P/whitebox/{id}`，直到 `status` 为 `ready`（带 `work`，即素材库作品，以及 `early_steps`）或 `failed`（按 `error` 修代码重新提交，最多重试 3 次，再告诉用户）。让用户确认渲染出的场景后，用 `media.references: [{"library": "<work>", "early_steps": K}]` 生成，`K` 约为一采步数的 3/8 并四舍五入（8 步为 3，20 步为 8，答复里有 `early_ratio`）。

MCP 工具：`freevideo_whitebox_submit`、`freevideo_whitebox_read`。CLI：`./freevideo whitebox submit scene.json`、`./freevideo whitebox get wb0123456789`。

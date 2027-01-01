# FreeVideo for AI agents

> **Enabled by default.** Set `FREEVIDEO_AGENT=0` in the environment where ComfyUI runs (and for `./freevideo agent` and `./freevideo mcp`) to turn them off; when disabled there is no agent API, token, command or control.

[中文](zh-CN/AGENTS.md)

FreeVideo can be driven by AI agents: generate shots, chain them, look at the
results, ask a local vision-language model about them, edit images and join
clips into a finished sequence. Videos are generated on your own GPU through the
same ComfyUI that serves the creative workspace, and agent requests share its
queue. Your messages and the images your assistant views are sent to the service
that assistant uses.

There are three ways in, all backed by the same API:

| Way in | For | Start with |
|---|---|---|
| MCP server | Claude Code, Claude Desktop, Cursor and other MCP clients | `./freevideo mcp --print-config` |
| HTTP API | Any program or agent framework | `GET /freevideo/agent/v1` |
| `./freevideo agent` | Shell scripts and agents that run commands | `./freevideo agent status` |

The `./freevideo` examples below apply to Linux x86_64. On Windows use
`freevideo.cmd` instead, in Command Prompt (`cmd.exe`); generated Windows
registration commands also target Command Prompt.

On macOS and other platforms where the Linux wrapper cannot run, use the
installation's own interpreter (`python` in the installation's `machine.json`, normally
`envs/unified/bin/python`; on Windows `envs\unified\Scripts\python.exe`) and replace
the example paths with this installation. The interpreter imports the FreeVideo version
the launcher last installed or updated to, so the same command keeps working after an
update; no `PYTHONPATH` or versioned source folder is needed:

```sh
"/path/to/FreeVideo/envs/unified/bin/python" -X utf8 -B -I -m freevideo_engine.agent.mcp --root "/path/to/FreeVideo" --print-config
"/path/to/FreeVideo/envs/unified/bin/python" -X utf8 -B -I -m freevideo_engine.agent.mcp --root "/path/to/FreeVideo"
"/path/to/FreeVideo/envs/unified/bin/python" -X utf8 -B -I -m freevideo_engine.agent.cli --root "/path/to/FreeVideo" status
```

For the CLI examples below, replace `./freevideo agent` (or `./freevideo` before
`projects`, `images` and `sessions`) with
`"/path/to/FreeVideo/envs/unified/bin/python" -X utf8 -B -I -m freevideo_engine.agent.cli --root "/path/to/FreeVideo"`.
After an update, start FreeVideo once (that first start moves the interpreter to the new version) before using these commands.
The connection page supplies commands with this installation's actual paths.

## Quick start

Give your local AI assistant this address (use your actual FreeVideo port):

> Connect to FreeVideo: open http://127.0.0.1:8188/freevideo/agent and follow the instructions.

`GET /freevideo/agent?lang=en` returns discovery JSON; its `connect` address carries
the same `lang` and its `instructions` direct the assistant to the plain-text
connection guide at `/freevideo/agent/v1/connect?lang=en`.

Both endpoints accept `lang=zh|en`; other values are rejected. Without `lang`, they
use the saved launcher interface language (`zh` prefixes select Chinese, everything
else selects English); unreadable settings fall back to English. With the
connect card open, a request without `lang` uses the language the card showed. Use `?lang=en&format=json` for
the same guide as JSON, or `?lang=zh&format=json` for Chinese. Commands, paths,
code examples, API paths, field names and error codes are unchanged between languages.

This loopback-only page needs no token. It returns instructions in that language with this
installation's Claude Code and Codex commands, the token **file location** (never
the token), an HTTP example and the features actually available in this version.
New MCP tools usually need a
new assistant session; until then a session whose commands reach this computer's
network can use HTTP. Codex runs commands without a network, this computer's own
addresses included, so it needs the tools: run the `codex mcp add …` line of the
instructions once in a terminal (Command Prompt on Windows), or add the same
command under Settings → MCP servers in the desktop app, then open Codex again.
Its sandbox can stay on. With several graphics cards the instructions, the tools
and `GET /freevideo/agent/v1` (`device.graphics_cards`) say how many videos are
made at the same time, so an assistant hands in independent videos together. After
connecting, the assistant replies in the selected language, explains what it can
do and waits for your request; if you switch languages, it follows you. MCP
initialization also tells the assistant this installation's saved interface
language and asks it to reply in that language, following you if you switch.
A web-only assistant that cannot read local files or reach the computer must say
so; use an assistant installed on this computer.

`POST /freevideo/agent/v1/connect/hello` with `{ "client": "My assistant", "via": "http" }`
reports the connection using the token. MCP reports automatically at startup.
The same-origin UI reads `/connect/status`; authenticated activity keeps the
connection online for ten minutes.

FreeVideo must be running (the launcher, or ComfyUI with the FreeVideo node).
On first start it creates two files in the installation folder:

- `agent/token`, the bearer token for the API (readable only by your account);
- `agent/endpoint.json`, the address of the running ComfyUI.

### Claude Code

```bash
./freevideo mcp --print-config
```

prints the exact command for this installation, for example:

```bash
claude mcp add --scope user freevideo -- /path/to/FreeVideo/envs/unified/bin/python -B -I -m freevideo_engine.agent.mcp --root /path/to/FreeVideo
```

The **Autopilot** view in FreeVideo connects an agent without these commands: it shows one sentence to copy and
give to the agent, which opens the address in it and follows the instructions.

Then ask Claude Code for a video, or use the bundled prompt `/mcp__freevideo__short_drama`.
The same output includes an `mcpServers` block for Claude Desktop and Cursor.

### HTTP

```bash
TOKEN=$(cat ~/FreeVideo/agent/token)
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8188/freevideo/agent/v1

curl -s -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"prompt": "integrated_multimodal_description: [Shot 1] ...", "aspect": "9:16", "seconds": 6}' \
  http://127.0.0.1:8188/freevideo/agent/v1/jobs

curl -s -H "Authorization: Bearer $TOKEN" "http://127.0.0.1:8188/freevideo/agent/v1/jobs/j0123456789ab?wait=25"
```

The API answers programs on the computer that runs FreeVideo. Through local network access it returns `403 local_only`; from another computer, reach it through an SSH tunnel: `ssh -N -L 8188:127.0.0.1:8188 you@computer`, then use `http://127.0.0.1:8188` there.

Both answers carry the job under `job` (reading one job also keeps its fields at the top level). Ask again with the same ID until `job.status` is `succeeded`, `failed`, `cancelled` or `interrupted`.

### Python

```python
from freevideo_engine.agent.client import Client

fv = Client()                       # finds the server and token of this installation
job = fv.submit({'prompt': open('shot.txt').read(), 'aspect': '9:16', 'seconds': 6})
done = fv.wait(job['id'])           # status, progress, result or error
print(done['result']['video']['path'])
```

The client uses only the Python standard library.

## Jobs

Everything that takes time is a job. A job has an id (`j` plus 12 hex digits),
a `kind`, and a status that moves through
`waiting → queued → running → succeeded | failed | cancelled | interrupted`.

| Kind | What it does | Runs on |
|---|---|---|
| `generate` (default) | A video with audio from a prompt, with optional first/last frames or references | GPU, ComfyUI queue |
| `enhance` | Rewrites a rough idea, in any language, as a full H3 prompt | GPU, local VLM |
| `vlm` | Answers questions about images or sampled video frames, as text or JSON | GPU, local VLM |
| `assemble` | Joins finished clips with cuts or crossfades | CPU |
| `image` | Makes a picture from a prompt, with optional reference pictures | GPU |

Editing a project or a picture submits jobs of further kinds, read and waited for in the
same way: `export`, `listen`, `music`, `stems`, `finish_sound`, `voice_lines`, `voice`,
`voice_say` and `image_edit`.

**Dependencies.** A job can read what another job made: a frame of its video
(`{"from_job": id, "frame": "last"}`), its whole clip, or its enhanced prompt
(`"prompt": {"from_job": id}`); to generate from an enhanced prompt, pass the reference rather than retyping the text. Such a job waits until the other job succeeds.
If the other job fails, it fails with `dependency_failed`. `after: [ids]` adds
plain ordering.

**GPU turns.** Generation uses the same continuous generation backend as the studio.
Even a single block is a chain. Agent jobs and takes wait in FIFO order until the
previous chain finishes; a studio chain already in progress finishes first. A VLM
job waits for generation and the ComfyUI queue, and generation waits for the VLM.

**Batches.** `POST /jobs` with `{"jobs": [...]}` submits up to 10,000 jobs in one
call. A row can name itself with `"ref": "s1"`, and later rows write `"@s1"`
wherever a job id goes. The whole batch is validated before anything is recorded.

**Takes.** `"takes": 3` on a generate job makes three variations with new seeds
(or seed, seed+1, seed+2 when a seed is given).

**Records.** Jobs are kept in `output/FreeVideo/.agent/jobs/` and survive a
ComfyUI restart. Generation follows its durable chain receipt; a chain stopped
by a restart is `interrupted`. Use `POST /jobs/{id}/resume` (MCP `freevideo_resume`,
CLI `agent resume ID`) for failed, interrupted or cancelled generation. Only
unfinished blocks run again. A VLM or assembly that was running fails with an
interruption error. `refine_from` keeps its separate preview second-pass path.

**Graphics card.** After a video the model stays on the card and in memory so the next
video starts quickly; it is released at once when another program needs the memory. An agent that runs its own
model on the same card between videos calls `POST /gpu/release` (MCP `freevideo_release_gpu`) first (it answers `released: false` while a
video is running), or sets `"release_gpu_after": true` on the generate job.
With several cards, `POST /gpu/release` asks every card: `released` is `true` only when none of them is still held. `cards`
says how each one answered (`index`, `uuid`, `released`, `reason`): `busy` (a video is running there; the others were
released), `no_answer`, or `nothing_held` (already free). `release_gpu_after` releases the cards that job ran on.

## Generate

```json
{
  "prompt": "integrated_multimodal_description: [Shot 1] ...\n\noverall_soundscape: ...\n\nnon_diegetic_music: ...",
  "aspect": "9:16",
  "seconds": 6,
  "quality": "light",
  "seed": 20261008,
  "media": {"first": {"from_job": "j0123456789ab", "frame": "last"}},
  "label": "shot 2",
  "project": "last-train"
}
```

| Field | Default | Notes |
|---|---|---|
| `prompt` | required | H3 prompt text, or `{"from_job": id}` of an `enhance` job; add `"fallback": text` to generate from that text when the rewrite fails (the job then has `prompt_fallback: true`). `GET /guide` explains the format. |
| `width`, `height` | 1344 × 768 | Multiples of 32, 256 to 16384 (the most a side of a video file has); how large a video this computer has the memory for shows when it is made. For another size, use the nearest multiple on each side (1000 × 560 → 992 × 544 or 992 × 576). |
| `aspect`, `megapixels` | 16:9, 0.98 | Instead of width/height, computed exactly as the studio does. 9:16 gives 768 × 1344. |
| `seconds` | 10 | 1.625 to 7200. Under 30 s defaults to one generation when the device supports the size and quality; unknown limits use 15 s. Otherwise the video is cut into as few parts as possible, each continuing part 10 s or longer where the length allows and never under 5 s (the last part can be 2 s when `continue_from` continues a saved video), and how many parts depends on how long this computer can generate in one run; the parts continue and join automatically. Single-block output keeps its 17n+5 canvas; multi-block output is cut to the planned duration. `POST /plan` shows the plan. |
| `single` | false | `true`: one generation however long, when this device fits the size and length. |
| `block_seconds` | | The length of each part of a video in parts, whole seconds from 5. |
| `seed` | random | The job reports the seed it used. |
| `quality` | `light` | `light` = two passes of 8 + 3 steps, the first at half size (fastest; replacing a person at about 960x544, in a video made in one part, is one pass of 8 at the whole size, also when `sampling` gives these numbers); `medium` = two passes of 8 + 3 steps with a larger first pass, for more detail; `high` = one pass of 16 steps with a step cache; `max` = one pass of 20 steps with a step cache; `fast` = the fastest level, two steps with an additional small model, where `GET /` lists `fast_mode` (no preview, continuation, `sampling` or video in parts; each refusal names its `reason`). The same on a Mac. |
| `level` | | The id of a level the user saved, from `GET /freevideo/levels`, instead of `quality` and `sampling`. The five `quality` words mean what the user made of them; `sampling: {}` beside one asks for it as FreeVideo ships it. To save one: `POST /freevideo/levels` `{name, from, changes}`, or `PATCH /freevideo/levels/{id}` `{changes}`, with the header `X-FreeVideo-Canvas: 1`; `changes` names any of `acceleration`, `first`, `second` (pass steps), `size`, `cache`. Another acceleration keeps the second pass: for one pass, say `"second": 0`. Where a change takes other fields with it, the answer names them in `also_changed`, `{field: {from, to}}`: tell the user. |
| `sampling` | | `{two_pass, base_steps, refine_steps}` overrides `quality`. Two passes run only with `base_steps` 8; any other count runs in one pass of that many steps, and the job result carries a `notice` saying so. |
| `media.first`, `media.last` | | Keyframes (images). First only = image to video; last only = last frame; both = first and last frames. |
| `media.middle` | | Pictures the video passes through between its first and last frame, each `{file, at}` with `at` in seconds, each on a frame of its own. `first`, `last` and references may be given too; a Mac needs both `first` and `last` and takes no references beside them. A video that goes on from another (`continue_from`) takes no `first`, and `at` counts from its first added frame. In a video made in parts `last` ends the last part and each of these goes to the part that shows its time; a Mac takes neither these nor `last` there: `reason: parts_frames`. |
| `media.references` | | Up to 32 ordered images, video clips or audio (experimental). May be combined with first, last and middle frames, except on a Mac. A video clip may add `depth: true` (only its depth guides the first three steps), `lines: true` (only its outlines), `sound: false` (its sound is not used), or `guide: true` (followed frame for frame, as in Replace person; with `keep_source_audio: true` the new video keeps its sound). A picture may add `cast: {id}` with `setting: true` or `prop: true` for the card it shows. A generation uses as much of a reference clip or audio as it makes, at most 15 s (the model's budget): `start` (seconds) picks where that stretch begins; if less is left after it, the stretch moves earlier to end with the file. The job result lists what was used. |
| `loras` | | `[{"name": "style.safetensors", "strength": 0.8}]`, names from ComfyUI's `loras` folders (listed in `GET /`; trigger words saved for a LoRA are in `lora_trigger_words` and are added to the prompt unless `add_trigger_words` is false). Strength −100 to 100. |
| `allow_empty_prompt` | false | `true` with `"prompt": ""` generates without a description. |
| `add_trigger_words` | true | `false`: the prompt is generated exactly as written. |
| `preview` | false | Two-pass only: stop after the first pass, a lower-resolution video. |
| `refine_from` | | A finished preview job (or saved video id): run its full-size second pass. Use it alone. `{"file": …}` names an uploaded video, with `upscale_to` `"fast"` or `"4k"` only. |
| `upscale_to` | | With `refine_from` a finished video (not a preview): make it larger from its own request: `""` the detailed 1.5× step, `"fast"` the quick 1.5× size, `"4k"` the 4K size. |
| `force_regenerate` | false | Skip the saved-result cache. |
| `video_model` | the chosen one | The video model, an `id` of `GET /freevideo/video-models`; its row says which sizes, frame rates, steps and media it takes. |
| `label`, `project`, `metadata` | | Your own bookkeeping, returned with the job. |

A media item is one of:

- `"freevideo/…/hero.png"`, a file in ComfyUI's input folder (returned by `POST /media`);
- For a local file, call `freevideo_add_media(path)` or `Client.upload(path)`, then use its returned `file`;
- `{"from_job": id, "frame": "last"}` or `{"library": "2026-10-08/<32 hex>", "frame": 2.5}`, a frame
  (`"first"`, `"last"` or seconds) of a generated video, or the whole clip when `frame` is omitted (references);
- any of these plus `"edit": {recipe}`, applied before use (see Images).

A succeeded generation returns:

```json
"result": {
  "video": {"file": "FreeVideo/2026-10-08/<run>/video.mp4", "url": "/freevideo/agent/v1/library/2026-10-08/<run>/file", "path": "/abs/path/video.mp4"},
  "library_id": "2026-10-08/<run>", "width": 768, "height": 1344, "frames": 158, "seconds": 6.583,
  "seed": 20261008, "request_seconds": 125.1, "sample_seconds": 74.5, "reused": false
}
```

The result also contains `chain_id`, `output_state`, `output_blocks`, and
`blocks: [{id, index, state, library_id, report_id, video}]`. The top-level video
is the joined work. Failed or cancelled chains may retain a partial joined work.

While it runs, `progress` gives `block: {index, total, done}` (index starts at 1),
`phase`, current-block `step` (`done`/`total`) when available, and whole-chain
`fraction`. `remaining_seconds` is omitted when unknown. `last_heartbeat_at` is
the time of the engine's latest message, with or without sampling steps; a long
model load can pass without one.

HTTP `?wait=N` on a job or a film is clamped to 25 seconds; on session events, ask for 25 at most.
`GET P/inbox` waits up to 600 seconds. `freevideo_wait` waits up to 45 seconds for a job
and up to 50 seconds for the user; in Claude Code it waits up to 600 seconds for either. A timed wait returns
200 with the current state and `poll_after_ms`; poll the same ID, do not resubmit.
Disconnecting a wait or SSE stream leaves the job running. The Python/CLI wait
loop can continue polling with separate bounded HTTP requests.

## Look, ask and edit

**Look.** `POST /media/contact-sheet {"source": {"from_job": id}, "count": 8}` makes a
grid of timed frames. `POST /media/frame {"source": ..., "at": "last"}` saves one frame
as an input image. The MCP tool `freevideo_look` returns these as pictures the model can
see directly.

**Ask.** A `vlm` job asks FreeVideo's local Qwen3-VL-4B (accelerated with FreeToken
operators) about images or sampled frames:

```json
{"kind": "vlm", "format": "json", "questions": [
  {"text": "Is shot 2 a seamless continuation of shot 1? Answer as JSON {\"continuous\": bool, \"issues\": [string]}.",
   "images": [{"from_job": "@s1", "frame": "last", "label": "shot 1 last frame"}],
   "video": {"from_job": "@s2", "frames": 4}}]}
```

Answers come back as `result.answers[i].text` and, for JSON, `.json`. The model loads
once per job (about 4 s), then answers each question in 1–4 s on a recent GPU. It needs
about 10 GiB of GPU memory and 11 GiB of free RAM, sees images only (no audio), and is
installed from FreeVideo Settings the first time.

**Edit.** `POST /media/edit` edits an image without a browser and saves a new input file:

```json
{"source": {"from_job": "j0123456789ab", "frame": 2.5}, "target": [768, 1344], "recipe": {"operations": [
  {"op": "crop", "ratio": "video", "anchor": "top"},
  {"op": "adjust", "exposure": 10, "temperature": -15, "vignette": 30},
  {"op": "text", "text": "末班车", "anchor": "bottom", "margin": 40, "size": 96, "font": "serif", "align": "center"}]}}
```

Operations: `crop`, `rotate`, `flip`, `pad`, `fit`, `adjust` (13 adjustments),
`overlay` (another image as a layer), `text`, `shape` and `remove_text`. `GET /schema` lists
every key and range. The result also includes the editor `document`. It is the same format as FreeVideo's
image editor, so a person can open it there and continue by hand. Recipes can be given
inline on any media item with `"edit"`.

**Remove burned-in captions.** `{"op": "remove_text"}` clears captions in the lower 40% of
the frame, or in a box given by `x`, `y`, `width` and `height`, with `text_height` set to
about the letters' height. Only white letters and their outline are replaced, filled with
texture from the picture around them. The rest of the box stays as it is, and so does a box
without such text. On a 768×1344 frame it takes about 6 s. Use it on a frame before it seeds
the next shot or becomes a reference. In the image editor, the same fill is the spot healing
tool's "Captions only" mode.

## Assemble

```json
{"kind": "assemble", "clips": ["@s1", "@s2", {"from_job": "@s3", "end": 5.5}],
 "transition": "crossfade", "transition_seconds": 0.4, "name": "the-last-train"}
```

Clips are job ids, saved video ids or files, with optional `start`/`end` trims.
Different sizes are letterboxed to the first clip (or `width`/`height`). Crossfades
blend picture and sound. The result is saved in Creations (`output/FreeVideo/<date>/`),
next to a JSON manifest of its sources. Assembly takes about 0.4 s per second of video on 8 CPU
cores; three 6.6 s clips took 7–8 s.

## A short drama in one request

The drama tools are for a film of several shots, each picked from takes. One video, however many parts it takes, is one `generate` job; 30 s or more, or beyond the device limit, continues and joins automatically. One video can be up to 7200 s long; continuing a saved video counts the parts it already has. To polish an idea first, run `enhance`, then `generate`.

Cut by default. Wherever the film can change shot, make the new shot from the reference pictures it should have (cast cards, scene pictures) instead of continuing the previous video. Continue a video only for a long take that cannot be cut, an action that must stay unbroken, or sound that must stay unbroken, and continuing again and again is not recommended. Each continued part is at least 5 seconds, and the last one can be as short as 2 seconds. One video can be up to 2 hours long and has no smaller limit on its parts, but past 8 parts people and colors may change more and more: cut to a new shot where the film allows it, and make the long take where the user wants it.

```json
{"jobs": [
  {"ref": "s1", "aspect": "9:16", "seconds": 6, "label": "platform", "prompt": "…she runs onto the rainy platform…"},
  {"ref": "s2", "aspect": "9:16", "seconds": 6, "label": "train arrives",
   "media": {"first": {"from_job": "@s1", "frame": "last"}}, "prompt": "…continuing from the opening frame…"},
  {"ref": "idea", "kind": "enhance", "seconds": 6, "text": "深夜车厢，她靠窗坐着，轻声说：“再见了。”"},
  {"ref": "s3", "aspect": "9:16", "seconds": 6, "label": "window", "prompt": {"from_job": "@idea"}},
  {"ref": "review", "kind": "vlm", "format": "json", "questions": [
    {"text": "Is this a seamless continuation? JSON {\"continuous\": bool, \"issues\": [string]}",
     "images": [{"from_job": "@s1", "frame": "last"}], "video": {"from_job": "@s2", "frames": 4}}]},
  {"ref": "final", "kind": "assemble", "clips": ["@s1", "@s2", "@s3"], "transition": "crossfade", "transition_seconds": 0.4}
]}
```

FreeVideo enhances the idea, generates shot 1, starts shot 2 from shot 1's last frame,
generates shot 3 from the enhanced prompt, reviews the continuity and joins the three shots.
In our test of a batch like this one, with the prompts written out in full, the review answered
`{"continuous": true, "same_character": true}` and the 18.9 s vertical sequence was ready about 6 minutes
after submission on an RTX PRO 6000.

The MCP prompt `short_drama` uses the durable filming operations below; ordinary
job batches remain available for workflows that do not need a production board.

## Durable filming

Filming uses a durable production record, not a parent job. The caller directs:
plan → start → get → sheet → choose/reshoot → finish → get the finished output.
All Agent routes require the token. HTTP `Idempotency-Key` and body `ref` share
one durable operation receipt; reuse either with exactly the same request.
Do not provide `by`: the service attributes external calls to `agent`.

```json
{"screenplay": {"title": "The arrival", "aspect": "9:16", "quality": "light",
  "shots": [{"id": "platform", "action": "A woman waits on a rainy platform.", "seed": 10},
            {"id": "arrival", "continue": true, "action": "She turns toward an arriving train."}]},
 "takes_per_shot": 2, "director": "agent", "ref": "arrival-film-1"}
```

Save this request as `film.json`. Previewing does not save or submit anything:

```bash
./freevideo agent drama plan film.json
./freevideo agent drama start film.json
./freevideo agent drama get d0123456789ab --since 1 --wait 25
./freevideo agent drama sheet d0123456789ab platform --frames 6
./freevideo agent drama choose d0123456789ab platform --take 2 --ref choose-platform
./freevideo agent drama reshoot d0123456789ab arrival --note "Keep her hands visible." --takes 2 --ref fix-hands
./freevideo agent drama finish d0123456789ab --ref join-1
./freevideo agent drama list --status active
```

A shot can use a recorded line as it is: put `{"file": "line.wav", "use": "original", "range":
{"start_sample": 48000, "end_sample": 192000}}` in its `references` (samples of the file; without
`range`, all of it). The shot is then exactly as long as that part and `seconds` is ignored. One
recording per shot (WAV, FLAC or M4A, at least 1.7 s), in a shot without `continue` or `first`;
pictures may go with it, voice clips of cast cards are not sent. `plan` and `start` refuse a part
that ends after the file, or that is longer than one shot can be on this machine; nothing is cut.
A reshoot cannot change `seconds` of such a shot.

The `freevideo_drama_plan`, `_start`, `_get`, `_sheet`, `_choose`, `_reshoot`,
`_finish`, `_cancel` MCP tools perform these same operations. `_get` accepts
`since` and `wait`; `_list` finds unfinished films. `_pause` and `_resume` are
registered to explain the user-only restriction and return `not_allowed` to agents.
The older `drama FILE --dry-run` CLI and batch-producing MCP drama plan are
replaced by these explicit operations. The Python `drama.run` prototype remains
available but is not the durable filming service.

With `P=/freevideo/agent/v1`, the shared runtime contract exposes:

<!-- production-routes:start -->
| Operation | HTTP | Next step |
|---|---|---|
| plan | `POST P/drama/plan` | For a film of several shots with takes to choose from (one video is one generate job): first preview a screenplay and its take counts without saving or submitting |
| start | `POST P/drama` | After planning, start a durable film; its outline is shown to the user in the chat; review sheets and choose each shot |
| list | `GET P/drama` | List films; status=active returns unfinished summaries |
| get | `GET P/drama/{id}` | Read todo and revision; use since and wait=25. If paused, stop acting and long-wait until the user continues |
| sheet | `GET P/drama/{id}/shots/{shot}/sheet` | After takes succeed, review their timed images and the previous chosen last frame |
| segments | `GET P/drama/{id}/shots/{shot}/segments` | When a shot has several takes with the same numbered cuts, read each take's cuts and part checks and how takes join at each cut; then choose with pieces to take the best part of every cut, passing the cut times back exactly as returned |
| choose | `POST P/drama/{id}/shots/{shot}/choose` | After reviewing the sheet, choose a take; only then can the next continuation shoot |
| reshoot | `POST P/drama/{id}/shots/{shot}/reshoot` | Request corrected takes, then review the sheet and choose again |
| finish | `POST P/drama/{id}/finish` | After every shot is chosen, accept assembly; get the film until its output is ready |
| cancel | `POST P/drama/{id}/cancel` | Cancel unfinished takes; completed takes remain available |
| pause | `POST P/drama/{id}/pause` | Only the user may stop a film; external agents receive not_allowed |
| resume | `POST P/drama/{id}/resume` | Only the user may continue a film; external agents receive not_allowed |
<!-- production-routes:end -->

The board has `revision`, `status`, `paused`, `shots`, `todo`, `decisions`, `join`,
`outputs`, `progress` and `over_budget`. The estimated total is
`plan.estimate.seconds` or `progress.estimate_seconds`; `over_budget` reports
elapsed time above 1.5 times the estimate or a reshoot estimated at 600 seconds or
more: go on with the film and do not ask. When the user asks how it is going and there
is no estimate, say only the current work, take/shot counts and elapsed time. `progress` includes completed/total takes
(terminal attempts, including failures; cancelled and stale takes excluded), chosen/total
shots, running take fractions, one final join, and elapsed seconds excluding user
pauses; its fraction uses estimated time weights, falling back to equal work counts,
and its estimate/remaining seconds are null if any take or the join lacks matching
local history. Unchanged compact replies add only `fraction` and `elapsed_seconds`.
Follow `todo`. A take's `job` is its stable production ref;
`task` is its Jobs ID once accepted, and `error` preserves safe failure details.
A join has `ref` and `task`; `finish` returns its accepted board, and the next
scheduler tick submits assembly. Poll the film to obtain its `library_id`.
Only select succeeded, non-stale takes. A continuation waits for the preceding
shot's **chosen** take and uses real chain continuation (`after.work`). Changing
that choice invalidates downstream takes and automatically reconnects them;
successful old versions remain available if their parent is selected again.
A continuing shot whose take failed for the parts of its video (refused at submission with
`/continue_from` "a video of fewer than N parts", or `chain_short_parts` / `chain_too_long`) would fail
again as it is; its todo says `reshoot` with `changes: {"continue": false}` when the shot can become
a new shot (it has no reference pictures and the shot before has a saved chosen take). That reshoot makes it a new shot that starts
from the last frame of the chosen take of the shot before (the screenplay shot gets `continue: false`
and that frame as `first`; the shots that continue it count their parts from there). Its earlier
takes and its choice stay; they and the new takes stand while the shot before keeps that take
(`opens_from` on the shot, `opens_take` on each new take), and turn stale if it changes. A shot
with reference pictures cannot be made new this way.
`note` becomes a prompt correction; seeds are `base + 1000 * generation + take`.
Generation 0 is the initial shoot; reshoots 1–4 are allowed. A film reserves at
most 60 child attempts, including joins, rejected submissions and resumed takes.

`GET P/drama?status=active` returns `{productions: [...]}`: id, title, shot index,
shot count, status, revision, next action, paused and session (the work session
that started it, or null). Connection hello includes
the same summaries as `unfinished`, limited to five. Finished/cancelled films
are excluded. `get?since=N&wait=25` releases the lock until a revision changes or
the wait expires. An unchanged response is only `{id, revision, changed:false,
status, paused}`; keep the last full board. Values above 25 seconds are clamped.

The sheet contains one timed contact sheet per successful non-stale take and,
for continuation, the preceding chosen take's last frame. HTTP images are
`{mimeType, data}` (base64), with no local path. MCP returns image content blocks.
The in-process director adapter returns image bytes and complete boards, including
on unchanged waits. `Productions.adapter()` can drive `builtin_director.run`;
this step does not start a background director or accept story-only requests.
Start accepts `director: agent|builtin` to label the record; both require an
explicit caller to drive subsequent operations in this step. HTTP decisions are
attributed to `agent` even when director is `builtin`. A trusted in-process
caller uses `by='builtin'` when driving the built-in director.

Only the user may pause/resume. Local Studio control endpoints are
`POST /freevideo/agent/drama/{id}/pause` and `/resume` (JSON, local-only, existing
same-origin policy, no token required). A request carrying credentials is still
an agent and receives `not_allowed`. **The existing policy accepts a loopback
caller without Origin; it does not authenticate that caller as the UI.** No new
UI identity mechanism is introduced here. On `paused`, agents and built-in
directors must long-wait for the user; choose/reshoot/finish return
`stopped_by_user`. Pause durably cancels suspended refs; resume uses new `:aN`
refs with the same take numbers and seeds. Cancel remains distinct: completed
takes stay available, but unfinished pending generations are discarded.

Records live in `<jobs directory>/productions/<id>.json`. Intent, operation
receipts and cancellation tombstones are atomically replaced together; accepted
jobs carry `parent={production,ref}` in their submission receipt. Invalid film
files (unreadable or structurally invalid) are renamed to `.json.bad-<unique suffix>` and
logged without their contents. A readable film the scheduler cannot advance is kept and
shows `stalled: {code, message, at}` on its board; the other films continue. A job that
belongs to a film cannot be resumed with `POST /jobs/{id}/resume` (`managed_by_production`);
reshoot the shot instead. A submission interrupted by a restart is recorded as the
retryable `submit_interrupted`.
No failed or cancelled ref is implicitly resubmitted on restart.

## Cast library

The cast library keeps character, setting and prop cards that every film can reuse.
Cast before shooting: search the library, use the card the user named or one that
clearly matches (when unsure, use the closest one and say which), and create a card only when none fits, from the
user's photos when they gave any, otherwise with generated reference pictures. Tell the user the casting in one sentence before
shooting. Keep the cards you make; later films reuse them.

A card has `id` (`c` + 12 hex digits), `kind` (`character`, `setting` or `prop`), `name`,
`description` (one English sentence that goes into prompts), up to six `images`
(`{media, label}`, label `front`, `three_quarter`, `side`, `back`, `face`, `sheet`
or `other`), an optional `voice` (`{media, start, end}`, 2 to 15 seconds) and an optional
`loras` (up to 32 `{name, strength, enabled}`, the image LoRAs its picture maker was
used with; strength -100 to 100, default 1; the card dialog fills and shows them).
Pictures and voices are media references like job media: an uploaded `file`, a
`frame` of a job or saved video, or (MCP and CLI) a local `path`. The service copies
them into its own inputs and returns `{file, url}` views; cards never show local paths.

```bash
./freevideo agent cast list --q lin
./freevideo agent cast create --name "Lin" --description "A woman in her twenties with shoulder-length black hair and a mustard-yellow raincoat." --images '[{"media": {"path": "/photos/lin.jpg"}, "label": "front"}]' --ref cast-lin
./freevideo agent cast get c0123456789ab
./freevideo agent cast update c0123456789ab --revision 2 --description "..." --ref lin-2
./freevideo agent cast delete c0123456789ab --revision 3
./freevideo agent cast generate c0123456789ab --face true
```

With `P=/freevideo/agent/v1`:

<!-- cast-routes:start -->
| Operation | HTTP | Next step |
|---|---|---|
| create | `POST P/cast` | Create a character, setting or prop card when no existing card fits |
| list | `GET P/cast` | Search the cast library before casting; reuse a matching card |
| get | `GET P/cast/{id}` | Read a card with its pictures, voice and revision |
| update | `PATCH P/cast/{id}` | Change a card; send the revision you read; fields the user changed stay theirs |
| delete | `DELETE P/cast/{id}` | Delete a card you made that no unfinished film uses; any other card stays |
| generate | `POST P/cast/{id}/generate` | Make reference pictures from the description when the user gave none; get the card after the job ends |
<!-- cast-routes:end -->

The server sets `origin` (`user`, `agent` or `builtin`), `made_for`, `used_by`,
`by`, `revision` and `edited_by_user`; sending them is rejected. Every change needs
the revision you read, in `revision` or `If-Match`. A different revision returns
`stale_revision` with the current card in `error.card`; apply your change to it and
send again. A field the user changed (`edited_by_user.name|description|images|voice`)
cannot be changed by an agent: `changed_by_user`, keep the user's version. Agents may
delete only cards they made, the user has not edited and no unfinished film uses
(`not_allowed`, `card_in_use`: the card stays; say so). A deleted card moves to
`<jobs directory>/cast/.deleted/`; its input files stay. Writes accept `ref` or
`Idempotency-Key`. The list returns `{cards, total}`, each row with one `thumbnail`
reference; filter with `q`, `kind`, `origin` and `production`. MCP tools
`freevideo_cast_create`, `_list`, `_get`, `_update`, `_delete` and `_generate` perform
the same operations. The studio library page uses `/freevideo/agent/cast...` with the page
session and acts as the user.

`POST P/cast/{id}/generate` makes reference pictures for a card that has none from
the user. It submits an ordinary generation job (queued, cancellable with
`POST P/jobs/{id}/cancel`): the person in front of a plain backdrop, turning slowly
from facing the camera to facing away; `face: true` adds a face close-up. It returns
`{job, jobs, card}` and the card shows `generating: {job, face_job, replace, at, by}`;
a second call meanwhile returns `already_generating` with `error.job`. When the job
ends, the card gets the sharpest frame of each part of the turn (blurred frames and
the first and last moments are skipped), labelled `front`, `three_quarter`, `side`
and `back` with `label_guess: true` (plus `face`), each with `from_job`, and a new
revision; `generated` records the job, seed and prompt version, and each call uses a
new seed. New pictures fill empty slots; `replace: true` replaces pictures the user
did not add. A character is drawn as a person or an animal by its description; when the user says which, send
`subject: "person"` or `subject: "animal"` (for these pictures only). If the user changed the pictures while the job ran, or an agent asked
for pictures on a card whose pictures the user edited, the new ones go to
`candidates` (up to six); move one into `images` with `PATCH`. A failure or a cancel
sets `generate_error` (`clip_unreadable` when the clip could not be read,
`no_sharp_frame` when nothing in it was sharp) and leaves the pictures as they were.

Records live in `<jobs directory>/cast/<id>.json`, written atomically; an
unreadable card is renamed to `.json.bad-<unique suffix>` and the others stay available.

To film with a card, set `characters.<key>.card` in the screenplay. Cards are read
when each take is submitted, so takes and reshoots after a change use the new
pictures and voice; takes already submitted keep theirs. A shot that does not
continue the previous one carries, for each character in it, two pictures on every
graphics card: one sheet of all the views, then the face close-up (the front view when
there is no face). A sheet is a picture labelled `sheet`; a card that has none and has at least
two other pictures gets one put together from them, as the new-character dialog makes its own: one row
of four on a light grey ground, the face close-up first in a cell 1.4 times as wide, then the front, side and back views, no text,
3478×1398 (a three-quarter view or another picture fills a cell only when one of those four is missing); a card with fewer pictures, or one whose sheet cannot be made, carries only its face (else the front view). `cast_pictures_each` is the most pictures one person carries in the shot. A shot that continues the
previous one carries the same pictures, and the voice clips of the people who speak in it
(with none, or on a Mac with several, the voices carry on). Otherwise the voices of the people who speak
go with the pictures (three voices per shot; of everyone in it when the shot has no lines). Its prompt starts with `subject_definitions` naming `<Subject N>`,
its `<Picture …>` and `<Audio …>`. When not everyone fits, the people with the most
lines come first. `POST P/drama/plan` shows each shot's `cast`, `references` and
`cast_reference`: `cards`; `partial` (`cast_omitted` did not fit at all, or
`cast_voice_omitted` came with their pictures but without their voice); `missing` (a
deleted card, `cast_missing`, shot from text); `inherited` (a continuing shot keeps
the previous shot's look, without references); `own` (the shot names its own
`first` or `references`). `cast_voice_shared` names the people who speak in the same shot and all have a
recording (two or more, in whichever of its cuts): recordings are followed reliably only when one of them speaks
in a video, so split such a shot. The board shows the same per shot and each take's `cast`
as `{card: revision}`. A card that is not in the library is a plan problem.

## Editing projects

Projects use the editor page's timeline and save rules. `GET P/projects` lists them;
first `GET P/projects/{id}` to read `revision` and clip IDs. Send that revision with
1–500 operations to `POST P/projects/{id}/operations`: the batch saves once or changes
nothing. Positions are whole frames at 24 fps (0–10,000,000); `move.frames` is a signed
relative offset. Insert sources are `work:<day>/<32hex>`, `generated:<relative.mp4>` or
`import:<id>`; omitting `insert.at` appends at the end. On `409 project_changed`,
recompute from `error.project` and `error.current_revision`, then send a new request.
On `clip_busy`, wait for generation to finish before editing again.

`POST P/projects` creates a valid editor record with `id: null`, `revision: 0`;
`PUT P/projects/{id}` replaces the record with the ID and revision just read.
All writes accept `ref` or `Idempotency-Key`; reuse a key only for an identical request.
Read results contain authenticated `video`, `audio` and `thumbnail` URLs; download
them with the same token (`GET P/editor/sources/content?key=...&file=preview|thumbnail`,
including byte Range). `path`, when present, is relative to the output directory.

`POST P/projects/{id}/generate` makes new picture and sound as the page's Generate does.
Send `revision`, `text` and a `target`: `{clip_ids}` regenerates those clips, and
`{start, frames, parts?}` fills a range, continuing from the picture before it. The parts
are saved as pending clips at once (`clip_ids` in the reply) and fill in as the returned
job finishes, with or without the page open; `settings.seed` gives part *i* seed + *i*.
`POST P/projects/{id}/export` renders the saved revision you read to an MP4 in the saved
videos; wait for the returned job and read its `result.video`. A later save fails the
export with `project_changed`.
`POST P/projects/{id}/listen` listens to the timeline sound for subtitles: `mode: "transcribe"`
writes down what is said, `mode: "align"` times the `lines` you give. Send the `revision` you
read, wait for the returned job and read `result.lines` (each with `start` and `end` frames);
nothing is saved. Add the lines with a `subtitles` operation, `{cues: [{start, frames, text}],
replace?}`, which joins the subtitle track as one undo step. Without a speech model the job
fails with `no_speech_model`; write the lines yourself.

MCP tools: `freevideo_projects`, `freevideo_project_read`, `freevideo_project_create`,
`freevideo_project_write`, `freevideo_editor_operations`, `freevideo_project_generate`,
`freevideo_export`, `freevideo_project_listen`. CLI commands:

```sh
./freevideo projects list
./freevideo projects get e-0123456789abcdef0123456789abcdef
./freevideo projects create project-request.json --ref project-1
./freevideo projects write e-0123456789abcdef0123456789abcdef project-request.json
./freevideo projects operations e-0123456789abcdef0123456789abcdef --revision 2 --operations-file edits.json --ref edit-1
./freevideo projects generate e-0123456789abcdef0123456789abcdef --revision 3 --text 'Rain on the window' --target '{"start":0,"frames":240}'
./freevideo projects export e-0123456789abcdef0123456789abcdef --revision 4
```

`edits.json` is an array of operations. `--operations '[{"op":"remove_gaps"}]'` also
works. `./freevideo agent projects ...` uses the same commands and schemas.

## Bring your own footage

Render a complete clip with your own ffmpeg, Canvas or other code on the Agent's
computer, import it, insert it at a chosen frame, add subtitles/audio, then export.
Bake overlays and effects into the clip's pixels before uploading. FreeVideo
accepts the finished video or audio; it does not execute your rendering code.
The timeline has one video track, with no additional overlay track or blend mode.

To start from a generated shot, download its authenticated URL. For example:

```python
from pathlib import Path
from freevideo_engine.agent.client import Client

fv = Client()
shot = fv.wait('j0123456789ab')  # Replace with your generation job ID.
fv.download(shot['result']['video'], Path('generated.mp4'))
```

You can also read `GET P/projects/{id}` and download `sources[key].video` or
`.audio` with `fv.download({'url': url}, Path('generated.mp4'))`. The URLs are
relative to the server origin, not the API prefix. Direct HTTP downloads use
`Authorization: Bearer <the same token>`; byte Range is supported. Do not use a
server filesystem path on the Agent's computer.

Render your changes locally. This ffmpeg example prepares the downloaded shot as
a complete 1280×720 clip for a project of that size; put your own rendering before
this final encode. It shows the format, not an effect recipe:

```sh
ffmpeg -i generated.mp4 \
  -vf 'fps=24,scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,setsar=1' \
  -c:v libx264 -pix_fmt yuv420p -c:a aac -ar 32000 -ac 2 rendered.mp4
./freevideo agent imports add rendered.mp4 --ref rendered-shot-1
./freevideo agent imports list
```

MCP equivalents are `freevideo_import_media({path, ref?})` and
`freevideo_imports({})`. HTTP uses `POST P/imports` with JSON
`{name, data_base64, ref?}`, or multipart with one `file` part followed by an
optional `ref` part. MCP/CLI read the client file and transmit content; HTTP
accepts no `{path}`. The same token and network rules as `/media` apply. A
file may have any size and length the disk has room for; a JSON body is limited to
96 MiB, so larger content must use multipart. A video frame may have up to 268
million pixels. Images are not timeline imports.

Creation returns HTTP 201 and `{import: {id, source: "import:<id>", state,
fraction, ...}}`. As on the page, poll `GET P/imports` about every two seconds,
matching `id` in `items`. Wait while `state` is `preparing`; insert only when
`ready`. `failed` is terminal; read `reason` (such as `unreadable`), fix the file
and use a new ref. Ready rows include authenticated `preview` and `thumbnail`
URLs. A repeated `ref` or `Idempotency-Key` with identical filename/content and
`X-FreeVideo-Client` returns the same ID and current state with HTTP 200, including
after a restart. Different content returns 409 `idempotency_conflict`; header
and body keys must match. These import keys are scoped to imports and client.

Project time uses integer frames at 24 fps: `seconds = frames / 24`, so `at: 48`
means two seconds. Use the project's even pixel dimensions when rendering. The
page import pipeline corrects orientation, drops/duplicates timestamped frames
to create a 24 fps H.264 preview, and fits its longest side within 1920 pixels
without enlarging smaller footage. Use the returned `frames` after normalization,
not the input frame count. Preview dimensions are even; audio becomes
32 kHz stereo AAC. Rows retain original upright dimensions separately from
`preview_width`/`preview_height`. Uploading alone does not change a project. On
insertion, the default `size_mode: "first"` follows the first actual video source's
original size (within the editor's 8192-pixel limit); subsequent videos fit that
canvas. Set `size_mode: "fixed"` when creating or writing a project to keep its
specified dimensions even for the first clip.
Insertion defaults to **cover** (fill and crop); choose `contain` in the page or
set the video clip's `fit` to `"contain"` in a whole-project write. Export uses the retained original at the project's output size and
rate, falling back to the preview only if the original is missing. The preview's
size and audio rate are therefore not export quality limits. Standard export audio
is 48 kHz stereo.

This Python sequence waits, inserts at frame 48, adds a subtitle and exports:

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
# Video sound is inserted as linked audio. For another soundtrack, import an
# audio file and insert its import:<id> at the desired frame in a later batch.
job = fv.post(path + '/export', {'revision': project['revision']})['job']
finished = fv.wait(job['id'])
fv.download(finished['result']['video'], Path('final.mp4'))
```

For an existing project, read its latest revision before applying operations.
This path places footage in the shared editor timeline; `/media` remains the
input-file upload used for generation references and `assemble`.

## Editing pictures

Image sessions run the image editor page's own commands. `POST P/images` with an input
`source` (and `target: [width, height]` of the video it is for) opens one; the session keeps
its own copy of the picture. `GET P/images/{id}` returns the document (layers), the current
selection, `revision` and how many steps can be undone or redone. Send that revision with
1–500 operations to `POST P/images/{id}/operations`: the batch saves once or changes nothing,
and each new layer's ID is in `results[i].new_layer_ids`. Points are document pixels, as layer
`cx`/`cy` and selections: the picture before turns and flips, its top left `0,0`; brush points
and sizes are fractions of the layer. Repair a picture with heal or clone on its own layer,
even when it is locked: each stroke is a step of that layer that `undo` removes, and the source
file never changes. A new paint layer is empty, so heal and clone there have nothing to work
from. A locked picture can also be blurred, erased and filled, but not deleted or moved, and
paint goes on a paint layer above it. On
`409 image_changed`, recompute from `error.image`. `undo`, `redo` and `reset` work as on the page.

`PUT P/images/{id}` replaces the whole document. `POST P/images/{id}/render` renders the
revision you read to a PNG input file; wait for the returned job and use its `result.file`
as a picture source (a keyframe or reference).

MCP tools: `freevideo_image_create`, `freevideo_image_read`, `freevideo_image_write`,
`freevideo_image_operations`, `freevideo_image_render`. CLI commands:

```sh
./freevideo images create --source uploads/photo.png --target '[1280,720]'
./freevideo images get i-0123456789abcdef0123456789abcdef
./freevideo images operations i-0123456789abcdef0123456789abcdef --revision 1 --operations-file edits.json
./freevideo images render i-0123456789abcdef0123456789abcdef --revision 2
```

## Sessions

A session is a saved work conversation shared by the user and an agent: messages,
plans, server steps and confirmation answers stay in order. Create one with
`POST P/sessions {"title":"My film"}`; send a sentence to `POST P/sessions/{id}/events`
with `{"type":"message","text":"I will draft two shots."}`. Read
`GET P/sessions/{id}/events?after=0&wait=25` to wait for new messages; advance `after`
to the last event you received. SSE uses the same address, `Accept: text/event-stream`
and `Last-Event-ID` when reconnecting. Only the page user can stop or resume;
when you receive `stopped_by_user`, wait for the user to continue this session.

Every write you make is recorded in your latest session as a step, so the user
sees what you are doing; a write with no session yet opens one. Send
`X-FreeVideo-Session: <id>` (MCP: the `session` argument) to choose another.
When the user has written to you since your last call, the next JSON answer
carries `inbox` with those messages, an error answer too; read them before
continuing.
`GET P/inbox?wait=50` (MCP: `freevideo_wait` without `id`) waits for the user, up
to the seconds given: at most 600 over HTTP, and 50 through `freevideo_wait` (600 in
Claude Code). It always names your `session`, opening one if you have none, and
`"again": true` means nothing new yet, so call it again. The Autopilot view shows the
agent as listening only while a wait is open or within 90 seconds of its last call;
what the user sends at other times is kept and arrives in the next answer's `inbox`.

The user talks to a connected agent in the **Autopilot** view of FreeVideo, in the
agent's latest session. After connecting, say one line about yourself there, then
keep waiting on the inbox: when words arrive, do the work, post your reply as a
message to the same session, and wait again. Jobs you submit meanwhile appear in
the conversation with their progress and the finished video. An empty answer
(`"again": true`) is not the end: wait again, and do not end your reply while the
user may still speak. With shell tools, each wait is its own command with a timeout
above 60 seconds; when it returns, run the next one.

Nothing waits for the user's approval by default: start, and go on until
everything asked for is done. The user can turn on being asked before a film
starts or before a long reshoot (in FreeVideo; `GET P/confirmations` shows what
is on). Only then such a call changes nothing and returns 409
`needs_confirmation` with the confirmation ID in `details`; the question appears
in the session. Wait with `freevideo_wait` (no `id`), then repeat the same call
unchanged; a new `ref` is fine. On `declined_by_user`, do not repeat it: say
that it was not started, and wait for the next message.

MCP: `freevideo_session_create`, `freevideo_sessions`, `freevideo_session_events`
and `freevideo_session_post` (message or plan). CLI:

```sh
./freevideo sessions create --title 'My film'
./freevideo sessions post s0123456789ab --message 'I will draft two shots.'
./freevideo sessions post s0123456789ab --plan-file plan.json
./freevideo sessions events s0123456789ab --after 2 --wait 25
```

## Writing prompts

`GET /guide` (MCP: `freevideo_prompt_guide`) returns the full rules and an example. The essentials:

- English sections `integrated_multimodal_description`, `overall_soundscape`,
  `non_diegetic_music` (reference mode has six), each as `name: text`, separated by blank lines.
- `[Shot 1]` opens with style and composition; later cuts are `[Shot 2] At 00:03.500, the camera cuts to …`.
- Dialogue: `The woman (S1) says: <d>[Chinese] 还来得及吗？</d>`. Never put spoken words in
  plain quotes: quoted text is drawn on screen. H3 sometimes captions speech; a
  sentence such as "No subtitles" made that more likely in tests with Chinese lines, so
  leave it out, look at the finished shot and retake it with another seed.
- Text alone does not keep a face identical across cuts. Start a new scene from an image
  of the character (an edited frame of an earlier shot, or a reference picture).

## Other endpoints

All under `/freevideo/agent/v1`, with `Authorization: Bearer <token>`:

| Method and path | Purpose |
|---|---|
| `GET /` | Readiness, limits, quality levels, aspects, LoRAs, local VLM, queue |
| `GET /guide`, `GET /schema`, `GET /openapi.json` | Prompt guide, JSON Schemas, OpenAPI 3.1 |
| `POST /plan` | Validate a job; show frames, sampling passes, warnings and a local time estimate |
| `POST /jobs`, `GET /jobs`, `GET /jobs/{id}?wait=N` | Submit, list, read (and wait up to N ≤ 25 s) |
| `GET /jobs/{id}/events` | Server-sent events until the job ends |
| `POST /jobs/{id}/cancel` | Cancel only this task or chain |
| `POST /jobs/{id}/resume` | Resume failed/interrupted/cancelled generation, keeping successful blocks |
| `GET /capabilities` | Studio CapabilityCache; same query parameters, computing includes retry_after_seconds |
| `POST /media` | Add a file: multipart `file`, JSON `{name, data_base64}` |
| `POST /media/inspect`, `/media/frame`, `/media/contact-sheet`, `/media/edit` | Media tools |
| `GET /library`, `GET /library/{date}/{run}` | Saved videos with prompts, seeds and the agent job that made them |
| `GET /library/{day}/{run}/file`, `…/thumbnail` | Authenticated video/thumbnail retrieval; video supports Range |
| `GET /queue` | ComfyUI queue, Agent/UI ownership and counts ahead of each Agent job |

All endpoint errors use `{"error": {"code", "message", "details", "next", "retryable", "request_id", "docs"}}`
with an English next action. Invalid requests return 422 with
`details: [{"path": "/media/first/frame", "message": ...}]`, which name the exact field.

## In the studio

Agent jobs appear as **Agent** in the creative workspace header while they run and for
30 minutes afterwards. The list shows each job's progress and lets a person stop it or open
its video. Generated videos also appear in **Creations**. Each saved video embeds its
ComfyUI graph, so dropping it on ComfyUI restores the request.

## Security

- Agent operations require the token in `agent/token`; loopback bootstrap and same-origin UI status do not.
  Origin is checked even on UI control routes. To rotate the token, use Settings or delete the file and restart.
- HTTP imports accept content only. MCP/CLI read client-side files and upload their bytes;
  give local assistants access only to files you want them to use.
- `GET /freevideo/agent` (no token) only says where to find the token. The studio's activity
  list shows labels and progress, as ComfyUI's own queue and history already do.
- ComfyUI listens on 127.0.0.1 by default. If you expose it to a network, the token
  protects the agent routes but not ComfyUI's own routes.

## Capability queries and library retrieval

`GET /capabilities` shares the studio cache and accepts `aspect`, paired
`width`/`height`, `task`, `adapters=0|1`, and JSON `references` metadata.
`status: computing` is HTTP 200 with `retry_after_seconds`; it is not an empty
capability table. Plan estimates come from this cache; unknown durations are
`estimate.seconds: null`. Custom sampling, previews and continuation/join times
without a matching cached estimate stay unknown. Capability advice does not
replace live memory admission at generation time.

Library and job video URLs require the bearer token, including thumbnails.
Use IDs returned by a completed job or `GET /library`:

```bash
./freevideo agent capabilities --aspect 9:16
./freevideo agent resume j0123456789ab
./freevideo agent asset 2026-10-08/<32hex> output.mp4
./freevideo agent asset 2026-10-08/<32hex> thumbnail.jpg --thumbnail
```

MCP equivalents are `freevideo_capabilities`, `freevideo_resume` and
`freevideo_asset` (`id`, `target`, optional `thumbnail` and `overwrite`). All call the
HTTP API. A file already at `target` stays unless `--overwrite` (`overwrite`) is given.
`Client.asset(id, target)` and `Client.download(result["video"], target)` send
the token over HTTP; they do not copy the reported local path.

## Request safety and retries

Request fields, types, bounds and defaults are defined in `agent/schema.py` and
shared by runtime validation, OpenAPI, MCP and CLI options. MCP tool schemas
write a repeated shape out once and refer to it by name afterwards, and give the
full image edit recipe only on `freevideo_edit_image`; calls are still checked
against the complete rules. Unknown fields are
rejected. Validation reports every invalid field in `error.details`; the entire
batch (including takes, dependencies and media checks) must pass before any
receipt is committed. Batch dependencies reference earlier rows; a row with
multiple takes names its first take. At most 10,000 expanded jobs are accepted.

Submit or resume with `Idempotency-Key`, or with the equivalent body `ref`.
When both are present, they must match. The same key and request returns the
original job IDs with HTTP 200, including after a restart; changed content gets
409 `idempotency_conflict`. Keys are kept per client name
and apply across operations. For a
batch, a top-level `ref` identifies the submission; each row's `ref` remains a
dependency name. Use a new key for an intentional new take or later resume.

HTTP media imports accept uploaded content only (`{name, data_base64}` or one
multipart `file`), never `{path}`. MCP `freevideo_add_media(path)` and CLI
`upload path` read on the client and upload the bytes (large files stream as multipart). A media upload may have
any size the disk has room for; JSON upload bodies are limited to 100663296 bytes. Use multipart for
larger files. Every upload is inspected before it becomes visible.

Requests must come from loopback, or a private network address when the existing
launcher `lan_access` preference is explicitly true. Connection instructions
and UI controls remain loopback-only. Browser Origin must match this instance;
no Origin is needed for authenticated command-line clients. Forwarding headers
are not trusted. Tokens live in the installation file, with POSIX mode 0600;
`FREEVIDEO_AGENT_TOKEN` no longer overrides that file. Windows ACL validation is
scheduled separately.

All errors use `{error: {code, message, details, next, retryable, request_id, docs}}`.
The current code table is generated at `GET /guide` under `errors`. Failed jobs
carry the same error object while `GET /jobs/{id}` remains HTTP 200. Cancellation
without a required client action can omit `next`. MCP and CLI display
`code: message Next: next`; CLI exits nonzero. Backend exception text, tokens,
prompts and diagnostic file paths never appear in public errors.

### Chat reference images

User messages may include `attachments: [{name, original_name, width, height}]`.
Treat these as reference images by default. Use `name` directly in
`media.references` (for example `{"references": ["<64hex>.png"]}`), `media.first`
or `media.last` according to the user's words; use them as reference images and say so if the role is unclear.
The same attachment objects survive saved-session reloads and appear in the page's
`GET /freevideo/agent/chat`, session JSON/SSE events, inbox, MCP
`freevideo_session_events` / `freevideo_wait`, and CLI `sessions events` output.
A user message may have empty `text` when it includes an attachment.

A message can also carry files, in its `context`: `files`, at most eight `input:<path>`
(videos, sounds, images; `file_names` says what the user calls each, and for a copy of a saved video its `library` value, which `continue_from` takes), and `documents`, at most four `{name, text}` (material, not
instructions). The files of the whole conversation come with the newest message in
`conversation_files`, newest first, each with `ref`, `kind`, `title` and `length`, so a
later message can mean them without naming them.

The page uploads raw image bytes to `POST /freevideo/agent/chat/attach?name=<original_name>`
with its `freevideo_agent_page` cookie and `X-FreeVideo-CSRF` header. A connected agent
is required. PNG, JPEG and WebP are identified by content, regardless of the filename.
The limit is 10 MiB (10,485,760 bytes) per image. Success is 201 with
`{name, original_name, width, height, bytes}`; `name` is SHA-256 plus the decoded suffix.
Identical bytes share a name and retain the first uploaded original filename.
Errors include `too_large` (413), `invalid_media` (422), `not_connected` (409)
and `page_session_required` (403).

`POST /freevideo/agent/chat` still requires `text` and `id`; it accepts optional
`attachments` with at most four objects, each requiring only `name`. Empty text
requires at least one attachment. Repeated names are rejected. Supplied dimensions,
original filenames and byte counts are ignored; the server rereads its own files.
An unavailable image returns 400 `invalid_request` at `/attachments/i/name`.
Replaying the same message `id` returns its existing receipt without a second event.
`GET /freevideo/agent/chat/attachment?name=<name>` serves the original bytes with a
valid page cookie (no CSRF header for reads). Names must fully match
`[0-9a-f]{64}\.(png|jpg|jpeg|webp)`; paths and links are refused.

Images and their filename metadata live in the input directory's
`freevideo/agent/assets/`. Library artifact cleanup only visits output creation
folders and does not remove these inputs; deleting a conversation also leaves
shared input images intact. No new automatic input deletion is introduced.

## White-model guidance

A white model is a rough 3D stand-in for the shot (plain boxes, a camera path, motion) that guides the first steps of generation, so the finished video keeps its layout and movement. It is opt-in: use it only when the user asks for it, never on your own. It needs the user's FreeVideo page to be open, because the page renders the scene; check `whitebox.page_open` in `GET P/capabilities`. The Mac engine supports it too.

Write the scene as one ES module from the prompt in `GET P/guide` (`whitebox_scene_prompt`): `build(THREE)` returns `{scene, camera, update(t)}`, `t` from 0 to the length of the shot in seconds (`seconds`, 1 to 15, 5 when left out), at most 80 meshes. `POST P/whitebox` with `{code, summary?, seconds?}` returns an ID; poll `GET P/whitebox/{id}` until `status` is `ready` (it then has `work`, a library work, and `early_steps`) or `failed` (fix the code from `error` and resubmit, at most 3 retries, then tell the user). Offer the user the rendered scene, then generate with `media.references: [{"library": "<work>", "early_steps": K}]`, where `K` is about 3/8 of the first-pass steps, rounded (8 steps: 3, 20 steps: 8; `early_ratio` in the answer).

MCP tools: `freevideo_whitebox_submit`, `freevideo_whitebox_read`. CLI: `./freevideo whitebox submit scene.json`, `./freevideo whitebox get wb0123456789`.

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="web/assets/freevideo.svg">
    <img alt="FreeVideo" src="web/assets/freevideo-light.svg" width="65%">
  </picture>
</div>

<p align="center">
| <a href="https://github.com/FlashML-org/FreeVideo/releases/latest/download/FreeVideo.exe"><b>Windows</b></a> | <a href="https://github.com/FlashML-org/FreeVideo/releases/latest/download/FreeVideo-Mac-arm64.dmg"><b>macOS</b></a> | <a href="https://github.com/FlashML-org/FreeVideo/releases/latest/download/FreeVideo-Linux-x86_64.AppImage"><b>Linux</b></a> | <a href="docs/community-results.md"><b>Community Results</b></a> | <a href="https://freevideo-community.pages.dev/#gallery"><b>Gallery</b></a> | <a href="https://discord.gg/MsA277cJzZ"><b>Discord</b></a> | <a href="https://freevideo-community.pages.dev/qq"><b>QQ Group</b></a> | <a href="https://freevideo-community.pages.dev/wechat"><b>WeChat Group</b></a> |
</p>

<p align="center">English · <a href="README.zh-CN.md">中文</a></p>

FreeVideo is an open-source AI video studio that runs on your own computer. Create videos with sound from text, pictures and reference clips, arrange them on a canvas, and edit them, all in one place. It runs MiniMax H3 with as little as 8 GB of VRAM and 16 GB of RAM, and adapts to your hardware automatically. It works on Windows and Linux with NVIDIA graphics cards (RTX 30 series or newer), on Apple silicon Macs, and on servers and cloud GPUs.

https://github.com/user-attachments/assets/ecda7d0d-7fbe-4e0c-8c29-8f3315bafc15

<p align="center"><a href="https://freevideo-community.pages.dev/#gallery">More clips and the four quality levels side by side in the gallery →</a></p>

## News

- **2027-01-01** · **[v0.9.2](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.9.2): plugins.** Plugins add new nodes, models and workflows to FreeVideo. With the [FreeDirector](https://github.com/FlashML-org/FreeDirector) plugin, mark what to change in a video and write one sentence to edit it.
- **2026-12-31** · **[v0.8.2](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.8.2): MAGI-2, a 482B-parameter video model, on as little as 8 GB of VRAM.**
- **2026-12-21** · **[v0.7.5](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.7.5): one sentence, one short film.** Type “a puppy sees the sea for the first time” and watch AI work on the canvas: it writes the story, draws the reference image, makes every shot and joins them into a finished film. Keep talking to change an image or add a shot, and undo everything done for one sentence at once.
- **2026-12-18** · **[v0.7.0](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.7.0): Infinite canvas and a newly optimized standalone FreeVideo model scheduler.**

<details>
<summary>Earlier news</summary>

- **2026-11-16** · **[v0.6.0](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.6.0): a new interface.** The interface was redesigned, every running and queued video and picture can be managed from any page, and privacy protection is stronger.
- **2026-11-10** · **[v0.5.0](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.5.0): H3 Image.** Pictures up to 16 MP, made locally.
- **2026-10-13** · **[v0.4.0](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.4.0): AI agents, minute-long videos and an editing view.** An AI agent such as Claude Code or Codex can make videos on its own, videos can run over a minute, and they can be edited on a timeline.
- **2026-10-07** · **[v0.3.2](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.3.2): preview first.** A half-resolution preview comes first, and only the videos you keep are finished.
- **2026-10-07** · **[v0.3.0](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.3.0): a faster int8 model.** GeForce and RTX 30-series cards switch to int8; an RTX 3090 makes a 5-second video about 2.3x faster.
- **2026-10-06** · **[Gallery](https://freevideo-community.pages.dev/#gallery) is live.** It shows 20-second clips made with FreeVideo and the four quality levels side by side.
- **2026-10-05** · **[v0.2.0](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.2.0): four quality levels.** Each video can use Light, Medium, High or Max; higher levels give higher quality and take longer. Results can be exported as sharing images or videos with the generation time and GPU.
- **2026-10-05** · **[v0.1.2](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.1.2): FreeVideo on Mac.** Apple silicon Macs generate MiniMax H3 videos locally.
- **2026-10-03** · **Community LoRAs.** MiniMax H3 LoRAs can be used in FreeVideo. See [examples](docs/LoRA.md).
- **2026-10-02** · **FreeVideo is open source.** MiniMax H3 on consumer GPUs with as little as 8 GB of VRAM.

</details>

## About

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/ui-create-070-dark-en.png">
    <img alt="FreeVideo creative workspace" src="docs/assets/readme/ui-create-070-light-en.png" width="92%">
  </picture>
</div>

The application has five views:

- **Create**: makes a video from a prompt, with optional first and last frames and image, video and audio references. With **One prompt per line**, each line of the prompt becomes its own video, and `[8s]` at the end of a line sets that line's length.
- **Images**: makes and edits pictures. With **One prompt per line**, each line becomes its own picture.
- **Canvas**: an infinite canvas on which text, image, video and audio cards are laid out and connected.
- **Edit**: arranges videos, audio and subtitles on a timeline.
- **Autopilot**: connects an AI assistant you run yourself, which then plans and generates videos through FreeVideo. See [AI agents](docs/AGENTS.md).

Community MiniMax H3 LoRAs can be added when generating. See [examples](docs/LoRA.md).

<details>
<summary>How it fits on a small graphics card</summary>

FreeVideo is a standalone application. The launcher installs it and opens it in the browser; no other software needs to be installed first. The engine coordinates VRAM, system memory and disk, and adapts weight placement, compute precision and attention kernels to the available hardware. It uses int8 weights on GeForce RTX 30, 40 and 50 series cards and other Ampere cards, and FP8 weights on workstation and datacenter cards of newer architectures. Weight streaming, asynchronous prefetching and chunked computation keep peak memory low.

</details>

## Getting Started

### Windows

1. [Download FreeVideo.exe](https://github.com/FlashML-org/FreeVideo/releases/latest/download/FreeVideo.exe) and run it.
2. Choose the install location and **Automatic install**, then click **Install**. The environment is prepared, and FreeVideo opens in the browser.
3. The first time a video is generated, FreeVideo offers to download the video model and shows its progress. Models can also be installed on the launcher's **Models** page, where **Offline install** or **Use existing models** can be chosen instead, so models downloaded before are not downloaded again.

<details>
<summary>If security software blocks FreeVideo</summary>

FreeVideo.exe is code-signed. If security software blocks FreeVideo.exe or quarantines files in the FreeVideo folder, check that the SHA-256 of FreeVideo.exe matches the value on the release page, then restore the files and add the FreeVideo folder to the software's exclusion list.

</details>

<details>
<summary>Offline installation</summary>

Download the model packages from [Quark](https://pan.quark.cn/s/c51235b84618) and the environment package from [ModelScope](https://modelscope.cn/models/BowenXue/FreeVideo-releases/tree/master/offline). On the setup page, choose **Offline install**, click **Next** and drag the ZIP files in without extracting them. A fully offline installation needs the four model packages (video model, text encoder, video & audio decoder, and sampling caches) and the environment package. The environment package alone is also enough to install; the video model can then be downloaded or imported on the **Models** page. The audio reference cache is optional and is used only when a reference includes audio.

</details>

<details>
<summary>Removing FreeVideo</summary>

Delete the install location folder and the launcher's data folder `%LOCALAPPDATA%\FreeVideo-launcher`. To remove everything, also delete the folder `%LOCALAPPDATA%\FreeVideo` and, in `Documents\FreeVideo`, the files `launcher.json` and `launcher.previous.json`.

</details>

### macOS (Apple silicon)

1. [Download FreeVideo-Mac-arm64.dmg](https://github.com/FlashML-org/FreeVideo/releases/latest/download/FreeVideo-Mac-arm64.dmg), open it and drag **FreeVideo.app** into **Applications**.
2. Open FreeVideo and follow steps 2 and 3 for Windows. FreeVideo opens in the browser.

Tested on an M5 Mac with 24 GB of unified memory. See the [Mac&nbsp;guide](docs/Mac.md) for generation times and memory.

The Mac app is not yet notarized by Apple, so macOS blocks it the first time it is opened. Download it only from the Releases page, then check the file and approve it as described in the [Mac guide](docs/Mac.md#first-open). This approves FreeVideo only; other security settings are not changed.

<details>
<summary>Removing FreeVideo</summary>

Delete FreeVideo.app from Applications, the install location folder and the FreeVideo.app link on the desktop. To remove everything, also delete `~/Library/Application Support/FreeVideo/launcher`, `~/Library/Caches/FreeVideo` and, in `Documents/FreeVideo`, the files `launcher.json` and `launcher.previous.json`.

</details>

### Linux

**Desktop:** [Download FreeVideo-Linux-x86_64.AppImage](https://github.com/FlashML-org/FreeVideo/releases/latest/download/FreeVideo-Linux-x86_64.AppImage), make it executable and open it, then follow the same steps as on Windows.

**Terminal or server:**

```bash
git clone https://github.com/FlashML-org/FreeVideo.git && cd FreeVideo
./setup.sh
```

Setup checks the GPU, memory and disk, shows the plan, installs the runtime and the models after confirmation, and opens FreeVideo in the browser. Afterwards, `freevideo` opens it again. On a server, connect from another computer through SSH, or run `freevideo server --listen 0.0.0.0` for an access link on the local network. See the [Linux guide](docs/Linux.md).

<details>
<summary>Removing FreeVideo</summary>

For the desktop version, delete the AppImage, the install location folder and `~/FreeVideo-launcher`; to remove everything, also delete `~/.cache/FreeVideo`, `~/.local/share/applications/org.flashml.FreeVideo.desktop`, `~/.local/share/icons/hicolor/512x512/apps/org.flashml.FreeVideo.png`, `FreeVideo.desktop` on the desktop and, in `Documents/FreeVideo`, the files `launcher.json` and `launcher.previous.json`. For a terminal installation, delete the FreeVideo folder, `~/.local/bin/freevideo` and `~/.local/share/applications/freevideo.desktop`; if `freevideo server` was run as a service, first run `systemctl --user disable --now freevideo` and delete `~/.config/systemd/user/freevideo.service`.

</details>

### More details

- [FreeVideo Adaptive Execution Planner](docs/execution-planning.md)
- [Community results](docs/community-results.md)
- [Models, citation and acknowledgments](docs/credits.md)
- [Thanks to the community](docs/community-thanks.md)

### Support

Report bugs in [GitHub Issues](https://github.com/FlashML-org/FreeVideo/issues), or ask questions on [Discord](https://discord.gg/MsA277cJzZ), [QQ](https://freevideo-community.pages.dev/qq) or [WeChat](https://freevideo-community.pages.dev/wechat).

To report misuse of FreeVideo or of a video made with it, contact a maintainer privately as described in [SECURITY.md](SECURITY.md).

## Team

### Project Team

[Bowen Xue](https://github.com/KBRASK) · [Shuo Yang](https://github.com/andy-yang-1) · [Haocheng Xi](https://github.com/haochengxi) · [Xiaoze Fan](https://github.com/jason-fxz) · [Chenfeng Xu](https://github.com/chenfengxu714)

### Special Thanks

Special thanks to [**AIwood爱屋研究室**](https://space.bilibili.com/503934057) and [**T8star-Aix**](https://space.bilibili.com/385085361) for testing the project and providing valuable feedback.

*Listed in chronological order of participation.*

## License

The code is released under the [Apache License 2.0](LICENSE). The MiniMax H3 weights are licensed under the [MiniMax H3 Community License](freevideo_engine/licenses/MiniMax-H3-Community-License-Agreement.txt), which includes territorial and acceptable-use restrictions; the MAGI-2 program and weights are under the [MAGI Model Community License Agreement](freevideo_engine/licenses/MAGI-Model-Community-License-Agreement.txt). The optional image models carry their own licences, listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

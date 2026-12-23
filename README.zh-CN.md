<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="web/assets/freevideo.svg">
    <img alt="FreeVideo" src="web/assets/freevideo-light.svg" width="65%">
  </picture>
</div>

<p align="center">
| <a href="https://github.com/FlashML-org/FreeVideo/releases/latest/download/FreeVideo.exe"><b>Windows</b></a> | <a href="https://github.com/FlashML-org/FreeVideo/releases/latest/download/FreeVideo-Mac-arm64.dmg"><b>macOS</b></a> | <a href="https://github.com/FlashML-org/FreeVideo/releases/latest/download/FreeVideo-Linux-x86_64.AppImage"><b>Linux</b></a> | <a href="docs/zh-CN/community-results.md"><b>社区实测</b></a> | <a href="https://freevideo-community.pages.dev/#gallery"><b>作品展示</b></a> | <a href="https://discord.gg/MsA277cJzZ"><b>Discord</b></a> | <a href="https://freevideo-community.pages.dev/qq"><b>QQ 群</b></a> | <a href="https://freevideo-community.pages.dev/wechat"><b>微信群</b></a> |
</p>

<p align="center"><a href="README.md">English</a> · 中文</p>

FreeVideo 在计算能力 8.0 及以上的 NVIDIA 显卡（如 RTX 30 系列及更新，包括专业卡）上本地运行 MiniMax H3，最低需要 8GB 显存和 16GB 内存。它基于 [Video DeltaNet（VDN）](https://openvdn.github.io/)，并根据所运行的硬件选择加速路径。Apple 芯片 Mac 以预览版形式提供支持。

https://github.com/user-attachments/assets/ecda7d0d-7fbe-4e0c-8c29-8f3315bafc15

<p align="center"><a href="https://freevideo-community.pages.dev/#gallery">在作品展示中查看更多视频和四档质量对比 →</a></p>

## 更新动态

- **2026-12-21** · **[v0.7.5](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.7.5)：说一句话，做成一部短片。** 输入“小狗第一次看见大海”，AI 就在画布上现场创作：写故事、画参考图、生成每个镜头，再拼接成片。接着说话就能改图、加镜头，一句话做的改动可以一次撤销。
- **2026-12-18** · **[v0.7.0](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.7.0)：无限画布，全新优化的 FreeVideo 独立模型调度。**
- **2026-11-16** · **[v0.6.0](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.6.0)：全新界面。** 界面重新设计，正在生成和排队的视频与图片在任何页面都可以查看和管理，隐私保护进一步加强。
- **2026-11-10** · **[v0.5.0](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.5.0)：H3 Image 生图。** 8GB 显存起，可在本机生成最高 16 MP 的图片。
- **2026-10-13** · **[v0.4.0](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.4.0)：AI Agent、分钟级长视频和剪辑视图。** Claude Code、Codex 等 AI Agent 可以自行生成视频，视频长度可超过一分钟，并可在时间线上剪辑。
- **2026-10-07** · **[v0.3.2](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.3.2)：先出预览。** 先生成半分辨率预览，只有保留的视频才继续完成。
- **2026-10-07** · **[v0.3.0](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.3.0)：更快的 int8 模型。** GeForce 和 RTX 30 系显卡改用 int8，RTX 3090 生成 5 秒视频快约 2.3 倍。
- **2026-10-06** · **[作品展示](https://freevideo-community.pages.dev/#gallery)上线。** 展示 FreeVideo 生成的 20 秒视频，以及四档质量的并排对比。
- **2026-10-05** · **[v0.2.0](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.2.0)：四档质量。** 每个视频可选择轻量、标准、精细或极致；档位越高，质量越高，耗时越长。生成结果可导出为带生成耗时和显卡信息的分享图片或视频。
- **2026-10-05** · **[v0.1.2](https://github.com/FlashML-org/FreeVideo/releases/tag/v0.1.2)：支持 Mac。** Apple 芯片 Mac 可在本地生成 MiniMax H3 视频（预览版）。
- **2026-10-03** · **支持社区 LoRA。** 可在 FreeVideo 中使用 MiniMax H3 LoRA，参见[示例](docs/LoRA.zh-CN.md)。
- **2026-10-02** · **FreeVideo 开源。** 最低 8GB 显存，可在消费级显卡上运行 MiniMax H3。

## 简介

FreeVideo 是面向消费级显卡的 MiniMax H3 本地推理引擎和桌面应用，基于 [OpenVDN](https://github.com/OpenVDN) 的 8 步模型 [VDN-H3](https://huggingface.co/OpenVDN/vdn-minimax-h3) 和 [Video DeltaNet](https://openvdn.github.io/) 的混合注意力。

FreeVideo 是独立的应用。启动器完成安装后在浏览器中打开它，无需事先安装其他软件。引擎统一调度显存、内存与磁盘，并根据可用硬件调整权重放置、计算精度和注意力内核。GeForce RTX 30、40、50 系列和其他 Ampere 架构的显卡使用 int8 权重，更新架构的专业卡和数据中心卡使用 FP8 权重。权重流式加载、异步预取与分块计算用于降低峰值显存。

应用包含五个视图：

- **创作面板**：根据提示词生成视频，可选首帧、尾帧以及图片、视频和音频参考。打开**每行一条提示词**后，每一行生成一个视频，行尾写 `[8s]` 可单独设定该行的时长。
- **图像视图**：生成和编辑图片。打开**每行一条提示词**后，每一行生成一张图片。
- **无限画布**：在无限画布上以卡片形式排列文字、图片、视频和音频，并将它们相互连接。
- **剪辑视图**：在时间线上编排视频、音频和字幕。
- **AI 全自动**：连接你自己运行的 AI 助手，由它通过 FreeVideo 规划并生成视频。参见 [AI Agent](docs/zh-CN/AGENTS.md)。

社区 MiniMax H3 LoRA 可在生成时添加，参见[示例](docs/LoRA.zh-CN.md)。

## 快速开始

### Windows

1. [下载 FreeVideo.exe](https://github.com/FlashML-org/FreeVideo/releases/latest/download/FreeVideo.exe) 并运行。
2. 选择安装位置和**自动安装**，点击**安装**。运行环境准备完成后，FreeVideo 在浏览器中打开。
3. 第一次生成视频时，FreeVideo 会提示下载视频模型并显示进度。也可以在启动器的**模型**页安装模型，或在该页选择**离线包安装**或**使用已有模型文件夹**，以前下载过的模型不会重新下载。

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/ui-create-070-dark-zh.png">
    <img alt="FreeVideo 创作界面" src="docs/assets/readme/ui-create-070-light-zh.png" width="92%">
  </picture>
</div>

**安全软件：** FreeVideo.exe 带有代码签名。如果安全软件拦截 FreeVideo.exe 或隔离 FreeVideo 文件夹中的文件，请先核对 FreeVideo.exe 的 SHA-256 与发布页上的值一致，再恢复这些文件，并将 FreeVideo 文件夹加入该软件的排除列表。

**离线安装：** 从[夸克网盘](https://pan.quark.cn/s/c51235b84618)下载模型包，从[魔搭](https://modelscope.cn/models/BowenXue/FreeVideo-releases/tree/master/offline)下载运行环境包。在安装页面选择**离线包安装**，点击**下一步**，将 ZIP 文件直接拖入，无需解压。完全离线安装需要四个模型包（视频模型、文本编码器、视频与音频解码器、采样缓存）和运行环境包。只导入运行环境包也可以完成安装，视频模型之后在**模型**页下载或导入。音频参考缓存为可选项，仅在参考素材包含音频时使用。

**移除 FreeVideo：** 删除安装位置的文件夹和启动器的数据文件夹 `%LOCALAPPDATA%\FreeVideo-launcher`。要完全移除，还需删除 `%LOCALAPPDATA%\FreeVideo` 文件夹，以及 `文档\FreeVideo` 中的 `launcher.json` 和 `launcher.previous.json` 两个文件。

### macOS（Apple 芯片预览版）

1. [下载 FreeVideo-Mac-arm64.dmg](https://github.com/FlashML-org/FreeVideo/releases/latest/download/FreeVideo-Mac-arm64.dmg)，打开后将 **FreeVideo.app** 拖入**应用程序**。
2. 打开 FreeVideo，按 Windows 的第 2、3 步操作。FreeVideo 在浏览器中打开。

该预览版已在配备 24GB 统一内存的 M5 Mac 上测试。生成耗时和内存占用参见 [Mac&nbsp;说明](docs/Mac.zh-CN.md)。

Mac 预览版尚未经过 Apple 公证，因此第一次打开时会被 macOS 拦截。请只从 Releases 页面下载，再按 [Mac 说明](docs/Mac.zh-CN.md#首次打开)核对文件并允许打开。此操作只允许 FreeVideo，不改变其他安全设置。

**移除 FreeVideo：** 删除“应用程序”中的 FreeVideo.app、安装位置的文件夹和桌面上的 FreeVideo.app 链接。要完全移除，还需删除 `~/Library/Application Support/FreeVideo/launcher`、`~/Library/Caches/FreeVideo`，以及 `文稿/FreeVideo` 中的 `launcher.json` 和 `launcher.previous.json` 两个文件。

### Linux

**桌面：** [下载 FreeVideo-Linux-x86_64.AppImage](https://github.com/FlashML-org/FreeVideo/releases/latest/download/FreeVideo-Linux-x86_64.AppImage)，添加可执行权限后打开，之后的步骤与 Windows 相同。

**终端或服务器：**

```bash
git clone https://github.com/FlashML-org/FreeVideo.git && cd FreeVideo
./setup.sh
```

安装程序检查显卡、内存和磁盘并显示安装计划，确认后安装运行环境和模型，然后在浏览器中打开 FreeVideo。之后输入 `freevideo` 可再次打开 FreeVideo。在服务器上，可从另一台电脑通过 SSH 连接，或运行 `freevideo server --listen 0.0.0.0` 获取局域网访问链接。参见 [Linux 说明](docs/Linux.zh-CN.md)。

**移除 FreeVideo：** 桌面版删除 AppImage、安装位置的文件夹和 `~/FreeVideo-launcher`；要完全移除，还需删除 `~/.cache/FreeVideo`、`~/.local/share/applications/org.flashml.FreeVideo.desktop`、`~/.local/share/icons/hicolor/512x512/apps/org.flashml.FreeVideo.png`、桌面上的 `FreeVideo.desktop`，以及 `文档/FreeVideo` 中的 `launcher.json` 和 `launcher.previous.json` 两个文件。终端安装的版本删除 FreeVideo 文件夹、`~/.local/bin/freevideo` 和 `~/.local/share/applications/freevideo.desktop`；如果曾以服务方式运行 `freevideo server`，先运行 `systemctl --user disable --now freevideo`，再删除 `~/.config/systemd/user/freevideo.service`。

### 更多信息

- [FreeVideo 自适应执行规划](docs/zh-CN/execution-planning.md)
- [社区实测](docs/zh-CN/community-results.md)
- [社区致谢](docs/zh-CN/community-thanks.md)

### 支持

问题请提交到 [GitHub Issues](https://github.com/FlashML-org/FreeVideo/issues)，也可以在 [Discord](https://discord.gg/MsA277cJzZ)、[QQ 群](https://freevideo-community.pages.dev/qq)或[微信群](https://freevideo-community.pages.dev/wechat)提问。

如需举报有人滥用 FreeVideo 或用它生成的视频，请按 [SECURITY.md](SECURITY.md) 的方式私信维护者。

## 引用

FreeVideo 基于 VDN-H3。如果在研究中使用 FreeVideo，请引用 [Video DeltaNet 论文](https://arxiv.org/abs/2609.20744)：

```bibtex
@article{xi2026videodeltanet,
  title={Video DeltaNet: A Video-Native Hybrid Attention for Livestream Video Generation},
  author={Xi, Haocheng and Xie, Yiming and Zhao, Hexu and Zhang, Yiwen and Liu, Michael and Creavin, Thomas and Keutzer, Kurt and Li, Xiuyu and Lv, Zhaoyang and Xu, Chenfeng and Feng, Haiwen},
  journal={arXiv preprint arXiv:2609.20744},
  year={2026}
}
```

## 团队

### 项目团队

[Bowen Xue](https://github.com/KBRASK) · [Shuo Yang](https://github.com/andy-yang-1) · [Haocheng Xi](https://github.com/haochengxi) · [Xiaoze Fan](https://github.com/jason-fxz) · [Chenfeng Xu](https://github.com/chenfengxu714)

### 特别感谢

特别感谢 [**AIwood爱屋研究室**](https://space.bilibili.com/503934057) 和 [**T8star-Aix**](https://space.bilibili.com/385085361) 参与项目测试并提供宝贵反馈。

*按参与时间先后排列。*

## 致谢

感谢 [OpenVDN](https://github.com/OpenVDN) 提供 [Video DeltaNet / VDN-H3](https://github.com/OpenVDN/vdn-minimax-h3) 及其开源的模型权重、训练代码和推理实现。

感谢 Impossible Research 提供算力支持。

同时感谢 [MiniMax H3](https://huggingface.co/MiniMaxAI/MiniMax-H3) 提供基础模型，以及以下项目：
[Diffusers](https://github.com/huggingface/diffusers)、
[Hugging Face Transformers](https://github.com/huggingface/transformers)、
[SageAttention](https://github.com/thu-ml/SageAttention)、
[MiniMax H3 latent upscaler](https://huggingface.co/LBH-123-AI/Minimax_h3_latent_Upscaler)、
[t8star](https://huggingface.co/t8star) 整理的文本编码器权重和
[Qt for Python](https://doc.qt.io/qtforpython-6/)。

第三方组件的许可证见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## 许可证

代码以 [Apache License 2.0](LICENSE) 发布。模型权重适用 [MiniMax H3 社区许可证](https://huggingface.co/OpenVDN/vdn-minimax-h3-edge/blob/main/LICENSE)，其中包含地域和使用范围的限制。可选下载的图像模型适用各自的许可证，见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

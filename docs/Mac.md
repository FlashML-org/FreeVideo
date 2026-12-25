# Mac (experimental)

English · [中文](Mac.zh-CN.md)

FreeVideo runs MiniMax H3 locally on Apple silicon Macs with macOS 14 or later. Nothing else has to be installed first: if the Mac has no Git, FreeVideo downloads its own copy. Mac support is experimental and still being optimized.

## Installation

1. [Download FreeVideo-Mac-arm64.dmg](https://github.com/FlashML-org/FreeVideo/releases/latest/download/FreeVideo-Mac-arm64.dmg) and drag FreeVideo into Applications.
2. Open FreeVideo. It needs your approval the first time; see [First open](#first-open).
3. Keep **Automatic install**, choose an install location, and click **Install**. The environment is prepared automatically and FreeVideo opens in the browser; models are downloaded when they are first needed. To use models downloaded before, choose **Models → Use existing models** in the launcher after the installation and add their folder.

## First open

The Mac app isn't notarized by Apple yet, so macOS blocks it the first time and says it can't verify the developer. Before approving it, make sure the file is the official one:

1. Download it only from the [FreeVideo releases page](https://github.com/FlashML-org/FreeVideo/releases/latest).
2. In Terminal, run `shasum -a 256 ~/Downloads/FreeVideo-Mac-arm64.dmg`. The result should match the value in SHA256SUMS.txt on the release.
3. Open FreeVideo and dismiss the alert. Then, in **System Settings → Privacy & Security**, find FreeVideo, click **Open Anyway** and confirm.

This approves FreeVideo only. It doesn't turn off Gatekeeper or change your other security settings. If macOS says the file is damaged or contains malware, don't open it, and let us know. Once FreeVideo is notarized, this step goes away.

## Features

- Computation runs on the GPU through Metal; attention in sampling and video decoding uses MLX's fused kernels.
- Before each stage, attention head groups, chunk sizes and the number of resident transformer layers are set from the unified memory available at that moment.
- Macs download ConvRot int8 weights. On Apple M5 and newer, the large projections run as int8 on the GPU's Metal 4 tensor units; earlier Macs decode them to BF16 on the GPU as each layer loads.
- Layers that are not kept in memory stream from disk with read-ahead.
- Text prompts, first, middle and last frames, reference images, videos and audio, extending a video, longer videos in parts and two-pass sampling are supported. A request uses either frames or references, not both.
- Images are made with Qwen-Image 2.1, on a Mac with 16 GB of memory or more.

## Generation time

On an M5 with 24 GB of unified memory and about 14 GB available, at the Light level:

| Resolution | Length | Time |
| --- | --- | --- |
| 1344 × 768 | 10 s | about 42 min |
| 960 × 544 | 10 s | about 22 min |
| 512 × 512 | 1.6 s | about 3 min |

These times use the M5's int8 tensor units. Macs before the M5 run the same weights in BF16 and take longer. Mac support is still being optimized; more unified memory and newer chips shorten generation further.

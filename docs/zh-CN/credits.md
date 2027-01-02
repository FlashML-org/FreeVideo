# 模型、引用与致谢

感谢以下模型、方法和项目的作者开放权重、代码和论文，FreeVideo 建立在这些工作之上。

## 模型与方法

### 视频模型

- [MiniMax H3](https://huggingface.co/MiniMaxAI/MiniMax-H3)，MiniMax：基础模型。
- [MAGI-2](https://huggingface.co/sand-ai/MAGI-2)，Sand.ai：4820 亿参数的视频模型。与它一起使用的有 Qwen 团队的 [Qwen3.5-27B](https://huggingface.co/Qwen/Qwen3.5-27B)、Wan 团队的 [Wan2.2](https://github.com/Wan-Video/Wan2.2) VAE，以及 [εar-VAE](https://huggingface.co/earlab/EAR_VAE)。

### 加速：减少步数

- [VDN-H3](https://github.com/OpenVDN/vdn-minimax-h3)，[OpenVDN](https://github.com/OpenVDN)：采用 [Video DeltaNet](https://arxiv.org/abs/2609.20744) 混合注意力的 8 步模型。
- [pi-H3](https://huggingface.co/Lakonik/pi-H3)，Hansheng Chen 等：2 步生成，不需要 VAE 解码器，用于最快的档位。[文章](https://hanshengchen.com/blog/pi-h3/)、[论文](https://arxiv.org/abs/2611.22287)、[代码](https://github.com/Lakonik/LakonLab)。
- [MiniMax H3 Turbo](https://huggingface.co/lightx2v/Minimax-h3-Turbo)，lightx2v：8 步和 4 步 LoRA。[代码](https://github.com/ModelTC/Minimax-H3-Turbo)。
- [Pika H3 Flex Turbo](https://huggingface.co/Pika-Labs/Pika-H3-Flex-Turbo-LoRA)，Pika / Mellis, Inc.，其中的加速蒸馏来自 lightx2v：8 步 LoRA，也用于 4 步。
- [DMAD](https://huggingface.co/ZhengmingYu/DMAD)，Zhengming Yu 等：8 步和 4 步 LoRA。[论文](https://arxiv.org/abs/2610.02188)、[代码](https://github.com/Yzmblog/DMAD)。
- [FastH3](https://huggingface.co/FastVideo/FastVideo-FastH3-8-Step-V2)，FastVideo 团队：8 步模型。[代码](https://github.com/hao-ai-lab/FastVideo)。
- [MiniMax H3 Acc LoRAs](https://huggingface.co/alibaba-pai/MiniMax-H3-Acc-LoRAs)，Alibaba PAI：8 步 LoRA。[代码](https://github.com/aigc-apps/VideoX-Fun)。
- [MiniMax H3 Turbo LoRA](https://huggingface.co/larryvrh/MiniMax-H3-Turbo-Lora)，larryvrh：8 步 LoRA。

### 加速：注意力、缓存与其他

- [SageAttention](https://github.com/thu-ml/SageAttention)，Jintao Zhang、Haofeng Huang 等：量化注意力。Windows 版由 [woct0rdho](https://github.com/woct0rdho/SageAttention) 编译。
- [Veda](https://huggingface.co/Veda-Sparse/Minimax-H3-T2VA-Veda-8NFE-600Step-Preview)，Shihao Han 等：稀疏注意力。[论文](https://arxiv.org/abs/2605.30325)、[代码](https://github.com/veda-sparse/Veda-on-ComfyUI)。
- [MiniMax H3 FirstBlockCache](https://github.com/duckyshell/ComfyUI-MiniMaxH3-FirstBlockCache)，duckyshell：步间缓存。
- [h3.c](https://github.com/antirez/h3.c)，Salvatore Sanfilippo：Apple 芯片上的 INT8 矩阵乘法。
- [MiniMax H3 latent upscaler](https://huggingface.co/LBH-123-AI/Minimax_h3_latent_Upscaler)，LBH-123-AI：在两遍生成之间放大画面。

### 权重整理与适配

- [t8star](https://huggingface.co/t8star)：MiniMax H3 的量化文本编码器。
- [Alissonerdx](https://huggingface.co/Alissonerdx)：MAGI-2 的量化权重和少步数 LoRA，以及 MiniMax H3 的[角色替换 LoRA](https://huggingface.co/Alissonerdx/Minimax-H3-ComfyUI)。
- [mamad8c](https://github.com/mamad8c/ComfyUI-MAGI2-Mamad)：ComfyUI-MAGI2-Mamad，MAGI-2 程序改编自它和 Sand.ai 的 [MAGI-2](https://github.com/SandAI-org/MAGI-2)。
- [Comfy-Org](https://huggingface.co/Comfy-Org)：MiniMax-H3-Image、Qwen-Image-2.1 和 RIFE 的打包文件。

### 图像

- [MiniMax-H3-Image](https://huggingface.co/MiniMaxAI/MiniMax-H3-Image)，MiniMax。
- [Qwen-Image-2.1](https://huggingface.co/Qwen/Qwen-Image-2.1)，Qwen 团队。
- [MOSS-Image-SFT](https://huggingface.co/OpenMOSS-Team/MOSS-Image-SFT)，OpenMOSS 团队。

### 声音、语音与字幕

- [ACE-Step 1.5](https://github.com/ace-step/ACE-Step-1.5)，ACE-Step 团队：音乐，同时使用 [Qwen3-Embedding-0.6B](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B) 和 [vector-quantize-pytorch](https://github.com/lucidrains/vector-quantize-pytorch)。
- [CosyVoice 3](https://github.com/FunAudioLLM/CosyVoice)，FunAudioLLM：配音。
- [Bandit](https://zenodo.org/records/10160698)，Karn N. Watcharasupat 等：分离人声、音乐和音效。
- [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)，k2-fsa 团队：自动字幕，所用模型为 FunAudioLLM 的 [SenseVoice](https://huggingface.co/FunAudioLLM/SenseVoiceSmall)、OpenAI 的 [Whisper](https://github.com/openai/whisper)、NVIDIA NeMo 的 [Conformer-CTC](https://huggingface.co/nvidia/stt_en_conformer_ctc_small) 和 [Silero VAD](https://github.com/snakers4/silero-vad)。
- [Imagination Studio](https://github.com/drowzeys)，Keys 和 Sam Wasserman：节拍分析。

### 编辑与参考

- [SAM 2.1](https://github.com/facebookresearch/sam2)，Meta：选取并跟踪物体。
- [Depth Anything V2](https://github.com/DepthAnything/Depth-Anything-V2)，Lihe Yang 等：深度参考。
- [BiRefNet](https://github.com/ZhengPeng7/BiRefNet)，Peng Zheng 等：去除背景，基于 [Swin Transformer](https://github.com/microsoft/Swin-Transformer) 和 [PVT v2](https://github.com/whai362/PVT)。
- [Real-ESRGAN](https://github.com/xinntao/Real-ESRGAN)，Xintao Wang 等：放大到 4K。
- [Practical-RIFE](https://github.com/hzwer/Practical-RIFE)，hzwer：以每秒 48 或 60 帧导出。
- [YuNet](https://github.com/ShiqiYu/libfacedetection.train)，Shiqi Yu 等：人脸检测，通过 [Kornia](https://github.com/kornia/kornia) 使用。

### 提示词

- [Qwen3-VL](https://github.com/QwenLM/Qwen3-VL)，Qwen 团队：提示词增强，以及 MiniMax H3 的文本编码器。
- [FreeToken](https://github.com/FlashML-org/FreeToken)：在本机运行提示词模型。

## 软件与字体

[PyTorch](https://github.com/pytorch/pytorch)、[Diffusers](https://github.com/huggingface/diffusers)、[Hugging Face Transformers](https://github.com/huggingface/transformers)、[safetensors](https://github.com/huggingface/safetensors)、[ONNX Runtime](https://github.com/microsoft/onnxruntime)、[PyAV](https://github.com/PyAV-Org/PyAV)、[FFmpeg](https://github.com/FFmpeg/FFmpeg)、[uv](https://github.com/astral-sh/uv)、[micromamba](https://github.com/mamba-org/micromamba-releases)、[Qt for Python](https://doc.qt.io/qtforpython-6/)、[React](https://github.com/facebook/react)、[Three.js](https://github.com/mrdoob/three.js)、[QuickJS](https://github.com/PetterS/quickjs)、[OpenCC](https://github.com/BYVoid/OpenCC)、[Lucide](https://lucide.dev)、[Noto CJK](https://github.com/notofonts/noto-cjk) 和 [LXGW WenKai](https://github.com/lxgw/LxgwWenKai)。

第三方组件及其许可证的完整列表见 [THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md)。

## 引用

如果在研究中使用 FreeVideo，请引用：

```bibtex
@software{freevideo2026,
  title={FreeVideo},
  author={Xue, Bowen and Yang, Shuo and Xi, Haocheng and Fan, Xiaoze and Xu, Chenfeng},
  year={2026},
  url={https://github.com/FlashML-org/FreeVideo}
}
```

也请引用所用模型和加速方法对应的工作，链接见上。

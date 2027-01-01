# 模型、引用与致谢

## 模型

- [MiniMax H3](https://huggingface.co/MiniMaxAI/MiniMax-H3)，MiniMax：基础模型。
- [MAGI-2](https://huggingface.co/sand-ai/MAGI-2)，Sand.ai：视频模型。
- [VDN-H3](https://github.com/OpenVDN/vdn-minimax-h3)，[OpenVDN](https://github.com/OpenVDN)：采用 [Video DeltaNet](https://arxiv.org/abs/2609.20744) 混合注意力的 8 步模型。
- [pi-H3](https://huggingface.co/Lakonik/pi-H3)，Hansheng Chen 等：最快档使用的 2 步适配器。
- 启动器中可以选择的 MiniMax H3 加速方案：[lightx2v Turbo](https://huggingface.co/lightx2v/Minimax-h3-Turbo)（lightx2v）、
  [Pika H3 Flex Turbo](https://huggingface.co/Pika-Labs/Pika-H3-Flex-Turbo-LoRA)（Pika）、
  [DMAD](https://huggingface.co/ZhengmingYu/DMAD)、
  [MiniMax H3 Turbo LoRA](https://huggingface.co/larryvrh/MiniMax-H3-Turbo-Lora)（larryvrh）、
  [MiniMax H3 Acc LoRAs](https://huggingface.co/alibaba-pai/MiniMax-H3-Acc-LoRAs)（Alibaba PAI）、
  [FastH3](https://huggingface.co/FastVideo/FastVideo-FastH3-8-Step-V2)（FastVideo）。
- [Veda](https://huggingface.co/Veda-Sparse/Minimax-H3-T2VA-Veda-8NFE-600Step-Preview)，Veda-Sparse：稀疏注意力的选择器。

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

也请引用所用模型对应的工作，链接见上。

## 致谢

感谢以上模型的作者开放权重和代码。

同时感谢以下项目：
[Diffusers](https://github.com/huggingface/diffusers)、
[Hugging Face Transformers](https://github.com/huggingface/transformers)、
[SageAttention](https://github.com/thu-ml/SageAttention)、
[MiniMax H3 latent upscaler](https://huggingface.co/LBH-123-AI/Minimax_h3_latent_Upscaler)、
MAGI-2 程序所改自的 [MAGI-2](https://github.com/SandAI-org/MAGI-2)（Sand.ai）和 [ComfyUI-MAGI2-Mamad](https://github.com/mamad8c/ComfyUI-MAGI2-Mamad)（mamad8c）、
[t8star](https://huggingface.co/t8star) 整理的文本编码器权重、
[Alissonerdx](https://huggingface.co/Alissonerdx) 整理的 MAGI-2 权重和
[Qt for Python](https://doc.qt.io/qtforpython-6/)。

第三方组件的许可证见 [THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md)。

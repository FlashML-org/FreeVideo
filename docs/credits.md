# Models, Citation and Acknowledgments

## Models

- [MiniMax H3](https://huggingface.co/MiniMaxAI/MiniMax-H3) by MiniMax: the base model.
- [MAGI-2](https://huggingface.co/sand-ai/MAGI-2) by Sand.ai: a video model.
- [VDN-H3](https://github.com/OpenVDN/vdn-minimax-h3) by [OpenVDN](https://github.com/OpenVDN): an 8-step model with the hybrid attention of [Video DeltaNet](https://arxiv.org/abs/2609.20744).
- [pi-H3](https://huggingface.co/Lakonik/pi-H3) by Hansheng Chen and coauthors: the 2-step adapter of the fastest mode.
- Accelerations for MiniMax H3 that can be chosen in the launcher: [lightx2v Turbo](https://huggingface.co/lightx2v/Minimax-h3-Turbo) by lightx2v,
  [Pika H3 Flex Turbo](https://huggingface.co/Pika-Labs/Pika-H3-Flex-Turbo-LoRA) by Pika,
  [DMAD](https://huggingface.co/ZhengmingYu/DMAD) by its authors,
  [MiniMax H3 Turbo LoRA](https://huggingface.co/larryvrh/MiniMax-H3-Turbo-Lora) by larryvrh,
  [MiniMax H3 Acc LoRAs](https://huggingface.co/alibaba-pai/MiniMax-H3-Acc-LoRAs) by Alibaba PAI,
  [FastH3](https://huggingface.co/FastVideo/FastVideo-FastH3-8-Step-V2) by FastVideo.
- [Veda](https://huggingface.co/Veda-Sparse/Minimax-H3-T2VA-Veda-8NFE-600Step-Preview) by Veda-Sparse: the selector of sparse attention.

## Citation

If you use FreeVideo in your research, please cite:

```bibtex
@software{freevideo2026,
  title={FreeVideo},
  author={Xue, Bowen and Yang, Shuo and Xi, Haocheng and Fan, Xiaoze and Xu, Chenfeng},
  year={2026},
  url={https://github.com/FlashML-org/FreeVideo}
}
```

Please also cite the work behind the model you used, linked above.

## Acknowledgments

We thank the authors of the models above for their open weights and code.

We also thank the following projects:
[Diffusers](https://github.com/huggingface/diffusers),
[Hugging Face Transformers](https://github.com/huggingface/transformers),
[SageAttention](https://github.com/thu-ml/SageAttention),
the [MiniMax H3 latent upscaler](https://huggingface.co/LBH-123-AI/Minimax_h3_latent_Upscaler),
[MAGI-2](https://github.com/SandAI-org/MAGI-2) by Sand.ai and [ComfyUI-MAGI2-Mamad](https://github.com/mamad8c/ComfyUI-MAGI2-Mamad) by mamad8c, which the MAGI-2 program is adapted from,
the text encoder weights prepared by [t8star](https://huggingface.co/t8star),
the MAGI-2 weights prepared by [Alissonerdx](https://huggingface.co/Alissonerdx) and
[Qt for Python](https://doc.qt.io/qtforpython-6/).

Licenses of third-party components are listed in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).

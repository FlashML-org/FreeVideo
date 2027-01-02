# Models, Citation and Acknowledgments

FreeVideo is built on the work below. We thank the authors for their open weights, code and papers.

## Models and methods

### Video models

- [MiniMax H3](https://huggingface.co/MiniMaxAI/MiniMax-H3) by MiniMax: the base model.
- [MAGI-2](https://huggingface.co/sand-ai/MAGI-2) by Sand.ai: a 482B-parameter video model. It works with [Qwen3.5-27B](https://huggingface.co/Qwen/Qwen3.5-27B) by the Qwen team, the [Wan2.2](https://github.com/Wan-Video/Wan2.2) VAE by the Wan team and [εar-VAE](https://huggingface.co/earlab/EAR_VAE) by its authors.

### Acceleration: fewer steps

- [VDN-H3](https://github.com/OpenVDN/vdn-minimax-h3) by [OpenVDN](https://github.com/OpenVDN): an 8-step model with the hybrid attention of [Video DeltaNet](https://arxiv.org/abs/2609.20744).
- [pi-H3](https://huggingface.co/Lakonik/pi-H3) by Hansheng Chen and coauthors: generation in 2 steps without a VAE decoder, used by the fastest level. [Article](https://hanshengchen.com/blog/pi-h3/), [paper](https://arxiv.org/abs/2611.22287), [code](https://github.com/Lakonik/LakonLab).
- [MiniMax H3 Turbo](https://huggingface.co/lightx2v/Minimax-h3-Turbo) by lightx2v: 8-step and 4-step LoRAs. [Code](https://github.com/ModelTC/Minimax-H3-Turbo).
- [Pika H3 Flex Turbo](https://huggingface.co/Pika-Labs/Pika-H3-Flex-Turbo-LoRA) by Pika / Mellis, Inc., with the turbo distillation of lightx2v: an 8-step LoRA, also used at 4 steps.
- [DMAD](https://huggingface.co/ZhengmingYu/DMAD) by Zhengming Yu and coauthors: 8-step and 4-step LoRAs. [Paper](https://arxiv.org/abs/2610.02188), [code](https://github.com/Yzmblog/DMAD).
- [FastH3](https://huggingface.co/FastVideo/FastVideo-FastH3-8-Step-V2) by the FastVideo team: an 8-step model. [Code](https://github.com/hao-ai-lab/FastVideo).
- [MiniMax H3 Acc LoRAs](https://huggingface.co/alibaba-pai/MiniMax-H3-Acc-LoRAs) by Alibaba PAI: an 8-step LoRA. [Code](https://github.com/aigc-apps/VideoX-Fun).
- [MiniMax H3 Turbo LoRA](https://huggingface.co/larryvrh/MiniMax-H3-Turbo-Lora) by larryvrh: an 8-step LoRA.

### Acceleration: attention, cache and more

- [SageAttention](https://github.com/thu-ml/SageAttention) by Jintao Zhang, Haofeng Huang and coauthors: quantized attention. The Windows builds are by [woct0rdho](https://github.com/woct0rdho/SageAttention).
- [Veda](https://huggingface.co/Veda-Sparse/Minimax-H3-T2VA-Veda-8NFE-600Step-Preview) by Shihao Han and coauthors: sparse attention. [Paper](https://arxiv.org/abs/2605.30325), [code](https://github.com/veda-sparse/Veda-on-ComfyUI).
- [MiniMax H3 FirstBlockCache](https://github.com/duckyshell/ComfyUI-MiniMaxH3-FirstBlockCache) by duckyshell: the step cache.
- [h3.c](https://github.com/antirez/h3.c) by Salvatore Sanfilippo: the INT8 matrix product on Apple silicon.
- [MiniMax H3 latent upscaler](https://huggingface.co/LBH-123-AI/Minimax_h3_latent_Upscaler) by LBH-123-AI: enlarges the picture between the two passes.

### Prepared weights and adaptations

- [t8star](https://huggingface.co/t8star): the quantized text encoder of MiniMax H3.
- [Alissonerdx](https://huggingface.co/Alissonerdx): the quantized weights of MAGI-2 and its LoRA for few steps, and the [Character Swap LoRA](https://huggingface.co/Alissonerdx/Minimax-H3-ComfyUI) for MiniMax H3.
- [mamad8c](https://github.com/mamad8c/ComfyUI-MAGI2-Mamad): ComfyUI-MAGI2-Mamad, which the MAGI-2 program is adapted from together with [MAGI-2](https://github.com/SandAI-org/MAGI-2) by Sand.ai.
- [Comfy-Org](https://huggingface.co/Comfy-Org): the packaged files of MiniMax-H3-Image, Qwen-Image-2.1 and RIFE.

### Images

- [MiniMax-H3-Image](https://huggingface.co/MiniMaxAI/MiniMax-H3-Image) by MiniMax.
- [Qwen-Image-2.1](https://huggingface.co/Qwen/Qwen-Image-2.1) by the Qwen team.
- [MOSS-Image-SFT](https://huggingface.co/OpenMOSS-Team/MOSS-Image-SFT) by the OpenMOSS team.

### Sound, speech and subtitles

- [ACE-Step 1.5](https://github.com/ace-step/ACE-Step-1.5) by the ACE-Step team: music, with [Qwen3-Embedding-0.6B](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B) and [vector-quantize-pytorch](https://github.com/lucidrains/vector-quantize-pytorch).
- [CosyVoice 3](https://github.com/FunAudioLLM/CosyVoice) by FunAudioLLM: dubbing.
- [Bandit](https://zenodo.org/records/10160698) by Karn N. Watcharasupat and coauthors: separation of speech, music and effects.
- [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) by the k2-fsa team: automatic subtitles, with [SenseVoice](https://huggingface.co/FunAudioLLM/SenseVoiceSmall) by FunAudioLLM, [Whisper](https://github.com/openai/whisper) by OpenAI, [Conformer-CTC](https://huggingface.co/nvidia/stt_en_conformer_ctc_small) by NVIDIA NeMo and [Silero VAD](https://github.com/snakers4/silero-vad).
- [Imagination Studio](https://github.com/drowzeys) by Keys and Sam Wasserman: beat analysis.

### Editing and references

- [SAM 2.1](https://github.com/facebookresearch/sam2) by Meta: selects and follows objects.
- [Depth Anything V2](https://github.com/DepthAnything/Depth-Anything-V2) by Lihe Yang and coauthors: depth references.
- [BiRefNet](https://github.com/ZhengPeng7/BiRefNet) by Peng Zheng and coauthors: background removal, built on [Swin Transformer](https://github.com/microsoft/Swin-Transformer) and [PVT v2](https://github.com/whai362/PVT).
- [Real-ESRGAN](https://github.com/xinntao/Real-ESRGAN) by Xintao Wang and coauthors: upscaling to 4K.
- [Practical-RIFE](https://github.com/hzwer/Practical-RIFE) by hzwer: export at 48 and 60 fps.
- [YuNet](https://github.com/ShiqiYu/libfacedetection.train) by Shiqi Yu and coauthors, through [Kornia](https://github.com/kornia/kornia): face detection.

### Prompts

- [Qwen3-VL](https://github.com/QwenLM/Qwen3-VL) by the Qwen team: prompt enhancement and the text encoder of MiniMax H3.
- [FreeToken](https://github.com/FlashML-org/FreeToken) runs the prompt model on your computer.

## Software and fonts

[PyTorch](https://github.com/pytorch/pytorch), [Diffusers](https://github.com/huggingface/diffusers), [Hugging Face Transformers](https://github.com/huggingface/transformers), [safetensors](https://github.com/huggingface/safetensors), [ONNX Runtime](https://github.com/microsoft/onnxruntime), [PyAV](https://github.com/PyAV-Org/PyAV), [FFmpeg](https://github.com/FFmpeg/FFmpeg), [uv](https://github.com/astral-sh/uv), [micromamba](https://github.com/mamba-org/micromamba-releases), [Qt for Python](https://doc.qt.io/qtforpython-6/), [React](https://github.com/facebook/react), [Three.js](https://github.com/mrdoob/three.js), [QuickJS](https://github.com/PetterS/quickjs), [OpenCC](https://github.com/BYVoid/OpenCC), [Lucide](https://lucide.dev), [Noto CJK](https://github.com/notofonts/noto-cjk) and [LXGW WenKai](https://github.com/lxgw/LxgwWenKai).

The full list of third-party components and their licenses is in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).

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

Please also cite the work behind the models and acceleration methods you used, linked above.

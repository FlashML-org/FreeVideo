# Models, Citation and Acknowledgments

## Models

- [MiniMax H3](https://huggingface.co/MiniMaxAI/MiniMax-H3) by MiniMax: the base model.
- [VDN-H3](https://github.com/OpenVDN/vdn-minimax-h3) by [OpenVDN](https://github.com/OpenVDN): an 8-step model with the hybrid attention of [Video DeltaNet](https://arxiv.org/abs/2609.20744).
- [pi-H3](https://huggingface.co/Lakonik/pi-H3) by Hansheng Chen and coauthors: the 2-step adapter of the fastest mode.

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
the text encoder weights prepared by [t8star](https://huggingface.co/t8star) and
[Qt for Python](https://doc.qt.io/qtforpython-6/).

Licenses of third-party components are listed in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).

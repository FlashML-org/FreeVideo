# Experimental ROCm device services

This is groundwork for Linux AMD support, not a supported video-generation
installation. The launcher still installs NVIDIA dependencies. The Engine now has an
explicit experimental ROCm entry point for BF16 and FP8-storage/BF16 arithmetic,
but automatic policy admission remains disabled pending full video validation. Do not remove those gates based solely
on a passing small-kernel probe.

ROCm PyTorch deliberately exposes HIP devices through `torch.cuda`. On a Radeon
RX 9060 XT, `get_device_capability()` reports `(12, 0)`: those numbers do not
mean NVIDIA Blackwell. Hardware reports now retain the HIP version and
`gcnArchName`, and CUDA admission rejects ROCm before selecting NVIDIA FP8
policies. Old hardware JSON without the new optional fields remains readable.

The explicitly selected `get_backend('rocm')` provides allocator observations,
synchronization, BF16/weight-only policy validation and dense Torch Flash SDPA. It does not
select cuDNN, NVIDIA FP8/int8 kernels or silently fall back to CPU/math attention.
Small file-backed weight-transport and streaming checks now pass. Persistent
host-weight pinning and chunked feed-forward execution remain unvalidated.
The memory services currently describe a discrete GPU; unified-memory APU
admission needs a separate policy.

## Reproduce the checks

Use an existing ROCm PyTorch environment with access to the AMD GPU; no model
download or replacement of the production environment is needed. From the
checkout root:

```sh
python -m unittest discover -s checks -v
python -m scripts.probe_rocm
```

The GPU probe checks BF16 linear output and dense Flash SDPA on two sequence
lengths (128 and 257) against FP32 references, then emits hardware identity,
elapsed time and peak Torch allocation. Failures propagate rather than being
reported as support. On gfx1200, the tested Torch build requires opting into
experimental AOTriton before launching Python:

```sh
TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL=1 python -m scripts.probe_rocm
```

Validated on Radeon RX 9060 XT / gfx1200 with
`torch 2.16.0a0+rocm10.3.0a20261113`. This does not measure video quality,
generation speed, model memory requirements or VDN window-attention correctness.

## Remaining integration

- Select/install a tested ROCm runtime without NVIDIA-only packages or drivers.
- Validate VDN window attention, fused kernels, quantization and weight transport.
- Integrate ROCm into automatic planning and launcher policy admission.
- Validate the text encoder and video/audio decoders on the same runtime.
- Expand beyond the verified gfx1200 short clip: multiple seeds, production
  resolutions, audio listening and numerical parity before launcher admission.

## Reproduce in a clean container

See [the Podman quick start](../containers/rocm/README.md). The rootless script
was built and its complete component suite passed on RX7800XT/gfx1101, without
reusing a workstation Python environment.

## First complete gfx1200 clip

Native32B prompt encoding, eight512x288/39-frame sampling steps, and video/audio
decode completed with FP8-storage/BF16 arithmetic. All39H.264 frames and AAC audio
decoded; no nonfinite values, and first/middle/last frames visually match the fox
walking through snow. Encoding work206.26s; model load130.88s; sampling240.57s
(first step175.51s, later8.52–9.54s); decode/save101.10s. These are one bring-up
run with cold reads/compilation, not a steady-state benchmark or broad parity claim.

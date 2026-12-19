# Experimental ROCm performance observations

Measured on 2026-12-19 with the portable ROCm image, RX 7800 XT (gfx1101),
16 GiB VRAM, 62 GiB system RAM and kernel 7.3.9. The video recipe is the same
fox-in-snow prompt, seed 424242, 512×288, 39 frames and eight steps used in
[the container validation](../containers/rocm/README.md).

These are short-clip observations, not a production workload or a controlled
comparison with another video model.

## Text encoder: GGUF is not automatically faster

The default H3-specific Qwen3-VL-32B encoder is already quantized to NVFP4/AWQ.
An isolated experiment adapted the native encoder worker to load the matching
[leejet GGUF files](https://huggingface.co/leejet/MiniMax-H3-GGUF), revision
`eee1dd2f05b755b28bd1b785925cbfeebfcba9d9`. Both files passed their published
SHA-256 checksums. The adapter validated the native 50-layer, 5120-wide H3
layout, restored the vision patch-convolution shape, and used ComfyUI-GGUF
operations; it did not substitute a different Qwen model or tokenizer.

| Encoder storage | File size (decimal GB) | Worker work time | Encoder compute |
| --- | ---: | ---: | ---: |
| NVFP4/AWQ, default | 15.69 | 12.14 s | 3.39 s |
| GGUF Q4_K_M | 18.22 | 19.34 s | 4.35 s |
| GGUF Q2_K_M | 13.10 | 14.52 s | 3.01 s |

All three used local NVMe files, the same prompt and the worker's 14 GB GPU
budget setting. Times are one successful run each, including construction,
placement and encoding inside the worker, not complete video times. The GGUF
operations came from ComfyUI-GGUF commit `3ae2b682c5fdb77609171ceb66cc93f18b976ba1`
with gguf 0.19.0. All produced finite `[24, 5120]` H3 conditioning.
Torch peak allocated memory was 11.49–11.87 GiB under this placement policy;
smaller storage did not establish a lower minimum VRAM requirement. Standard
GGUF quants use dequantization with floating-point compute on this path.

The default encoder therefore remains unchanged. This experiment is not a
GGUF option in the portable generator, nor evidence of identical visual quality.
The GGUF files also lack llama.cpp architecture metadata, so a generic GGUF
CLIP loader alone does not accept them.

## Video weights and residency

The common MiniMax-H3 GGUF diffusion files contain the base H3 architecture.
FreeVideo uses the modified OpenVDN eight-step model and its hybrid attention;
the base GGUF files are not direct replacements for the prepared VDN cache.
A VDN GGUF storage/runtime implementation has not been validated here.

With compilation and file caches already populated, the 18-resident-block
recipe sampled in 87.32 s; 26 resident blocks took 82.19 s. Later steps settled
near 8.7–8.8 s in both. The 26-block run reserved 13.45 GiB versus 10.12 GiB
with 18. The small total-time difference in these single runs does not justify
raising the default memory requirement.

The original cold NFS run sampled in 232.39 s, including a 166.11 s first step.
Comparing that directly with a warm run would overstate the residency benefit.

## Storage and first-run costs

Use the default local model directory for performance testing:

```sh
bash scripts/rocm-podman.sh download
bash scripts/rocm-podman.sh generate --prompt 'A red fox walks slowly through a snowy forest. Static camera. Natural daylight. Quiet forest ambience, no music.'
```

The model directory defaults to `~/.local/share/freevideo-rocm/models`.
An NFS directory works through `FREEVIDEO_ROCM_MODELS`, but cold reads can
add minutes. The first cold NFS encoder run reported 221.87 s of worker work;
the local NVMe run above reported 12.14 s. This comparison combines storage
and cache state; it does not isolate a disk-only speedup. Model copying or
downloading and first-time kernel compilation are separate setup costs.

The complete portable command subsequently passed from the default local NVMe
model directory, with existing compilation caches:

| Subprocess phase | First cold NFS run | Local NVMe, warm compilation |
| --- | ---: | ---: |
| Preflight | 1.74 s | 1.73 s |
| Encode | 223.06 s | 14.93 s |
| Sample, including model load | 377.68 s | 92.00 s |
| Decode | 130.05 s | 26.34 s |
| Verify | 1.69 s | 1.64 s |
| Sum | 734.22 s | 136.64 s |

This is approximately 12m14s versus 2m17s for the same recipe, with the original
NVFP4/AWQ encoder and 18 resident blocks. No steps or frames were removed. All
39 H.264 frames decoded, audio was finite, and the middle preview visually shows
the requested fox walking through snow. Audio content was not assessed.
Local sampler-only time was 80.97 s; model construction/loading took 4.83 s.
One-time copying and checksum verification of the full 49.64 GB model set took
140.13 s and is excluded from generation times, as is initial image construction.

One-second samples during this complete run observed a maximum aggregate
container-process PSS of 12.28 GiB and device-wide VRAM usage of 14.54 GiB,
both during encoding. PSS excludes the host's reclaimable file cache and other
services; these observations do not establish a minimum system-RAM requirement.
The tested GPU still has 16 GiB VRAM. The faster total combines local storage
and previously compiled kernels; it is not a measured GGUF speedup.

A separate end-to-end video using the Q2 encoder's conditioning also passed
39-frame/nonblank and finite-audio verification; the middle preview shows a fox
walking through snow. This establishes that this experimental conditioning path
can complete the recipe, not quantization quality parity. It does not change the
default encoder choice above.

# Experimental AMD setup with Podman

This reproduces the ROCm bring-up environment without installing Python, ROCm or
FreeVideo into the host. It includes numerical GPU checks and an explicit short-video test; it does
**not** enable AMD generation in the normal launcher.

## Start here

You need Linux x86_64, an AMD GPU with the kernel driver working, and rootless
Podman with crun. Your user must be able to read/write `/dev/kfd` and the render
node under `/dev/dri` (usually render/video group membership; log out and back in
if you change it). Allow about30GB free for the first image build. Model weights
are not downloaded by these checks.

From the experimental branch:

```sh
git clone --branch feat/rocm-backend https://github.com/hartmark/FreeVideo.git
cd FreeVideo
bash scripts/rocm-podman.sh runtime-check
```

The script detects the architecture, builds the image if necessary, and runs:
BF16/Flash SDPA comparisons, actual VDN window attention, FP8-storage/BF16 GEMM,
file-backed weight streaming, and a random-weight hybrid module comparison.
A successful run ends with:

```json
{"status":"passed","scope":"component checks only; no video generation"}
```

A failure returns a nonzero exit code. The tests do not silently replace Flash
attention with math attention or claim video support from a basic device check.

For a shorter check or host diagnosis:

```sh
bash scripts/rocm-podman.sh doctor
bash scripts/rocm-podman.sh check
```

Subsequent runs reuse the image and compiler caches. The default cache/output
folder is `~/.local/share/freevideo-rocm`; changing it does not change host Python.
Use `bash scripts/rocm-podman.sh --help` for image, architecture and folder overrides.
`FREEVIDEO_ROCM_MODELS=/path/to/models` mounts existing model storage at `/models`
for further manual experiments. `shell` opens the same container environment.
There is no public HTTP port and no privileged-container requirement.

## What was checked

2026-12-18, clean rootless build on an Arch Linux host, kernel7.3.9, Podman6.2.1,
Radeon RX7800XT16GiB/gfx1101 and62GiB system RAM. No existing host Python venv,
private wheel mirror or workstation-specific image was used. First successful
build plus the component suite took4m24s, with an outer24GiB RAM/8CPU limit.

The same component families were also checked on RX9060XT/gfx1200 using the
original isolated bring-up environment. The clean container recipe itself has
so far been validated on gfx1101; this is not a claim about every AMD GPU.

The Containerfile pins the public AMD Torch/Triton release and VDN, patched
Diffusers and native encoder source commits. Upstream native-encoder requirements
are installed from that source version. `/opt/environment.txt` records the full
resolved Python environment of the built image. Nightly packages can eventually
be removed from the public index; this recipe does not silently select a newer
Torch version if its pin disappears.

Automatic launcher admission and production-shape parity are not validated.
The explicit short-clip command below is an experimental path.
See [the ROCm bring-up notes](../../docs/ROCm.md).

## Generate the short test clip

The explicit experimental command below runs the native prompt encoder, eight-step
sampler and video/audio decoder in separate processes, then checks every decoded
frame and the audio for invalid values. It does not enable the normal launcher's
AMD policy. Use a16GiB GPU for this tested recipe. The complete model set is
49.64GB; allow roughly90GB free for models, image/build layers and compiler caches.

```sh
bash scripts/rocm-podman.sh download
bash scripts/rocm-podman.sh generate --prompt 'A red fox walks slowly through a snowy forest. Static camera. Natural daylight.'
```

`download` streams checksums against the pinned model manifest. Already present
files are verified rather than downloaded again. `generate` reuses existing files
after size checks and runs offline. To use an already verified model directory:

```sh
FREEVIDEO_ROCM_MODELS=/path/to/freevideo-models \
  bash scripts/rocm-podman.sh generate --prompt 'A red fox in a snowy forest.'
```

Defaults are512×288,39frames,8steps,seed424242. The saved MP4, previews, validation,
stage logs and timings appear under `~/.local/share/freevideo-rocm/output/`.
First-run kernel compilation and cold model reads can dominate the total time.
The default image tag includes a fingerprint of the runtime source and pins,
so pulling code changes builds a new matching image automatically. An explicit
FREEVIDEO_ROCM_IMAGE override is treated as an advanced, user-managed image.

A low-level gfx1200 run has produced an H.264/AAC MP4 with all39frames decoded,
finite audio, and visually inspected first/middle/last frames showing the requested
fox walking through snow. Its sampling took240.57s including first-step setup;
later steps took8.52–9.54s. This is a single bring-up example, not production-shape
parity, broad quality validation or support for every AMD GPU.

The complete portable command also passed on RX 7800 XT / gfx1101 in the clean
container: 39 nonblank 512×288 H.264 frames at 24 fps and finite AAC audio. First
and middle previews visually show the requested fox walking through snow.
First full build-and-generate validation took 12m21s, including cold NFS reads and
compilation. Per-process wall times were encoding 223.06s, sampling stage 377.68s
(including model load), and decode stage 130.05s. Sampler-only time was 232.39s;
after its 166.11s first step, later steps took 8.67–10.26s. This is a functional
bring-up run, not a controlled hardware comparison or a minimum-RAM study.

For the local-storage follow-up, matching GGUF text-encoder measurements and
residency tradeoffs, see [ROCm performance observations](../../docs/ROCm-performance.md).

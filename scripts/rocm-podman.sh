#!/usr/bin/env bash
set -euo pipefail
usage() {
    cat <<'HELP'
Usage: bash scripts/rocm-podman.sh [doctor|build|check|runtime-check|shell]

Experimental FreeVideo ROCm environment for Linux AMD GPUs, using rootless Podman.
  doctor         Check host requirements and print the detected GPU architecture.
  build          Build the isolated image from public, pinned AMD Torch packages.
  check          Build if needed, then run BF16 and Flash SDPA numerical checks.
  runtime-check  Also test actual VDN window attention, W8A16 and weight streaming.
  shell          Open a shell in the isolated environment.

No model download or host Python installation is performed by these commands.
These kernel checks do NOT establish successful video generation.

Optional environment variables:
  FREEVIDEO_ROCM_ARCH       Override architecture detection, e.g. gfx1101.
  FREEVIDEO_ROCM_IMAGE      Override local image name.
  FREEVIDEO_ROCM_STATE      Cache/output directory (default: ~/.local/share/freevideo-rocm).
  FREEVIDEO_ROCM_MODELS     Model directory mounted at /models (default: STATE/models).

Requirements: Linux x86_64, Podman, AMD kernel driver exposing /dev/kfd and /dev/dri.
Your user must have access to those devices (commonly via render/video groups;
log out and in after changing membership). Run without sudo.
HELP
}
case ${1:-check} in -h|--help|help) usage; exit 0;; esac
command_name=${1:-check}
case $command_name in doctor|build|check|runtime-check|shell) ;; *) usage >&2; exit 2;; esac
[[ $(uname -s) == Linux && $(uname -m) == x86_64 ]] || { echo 'Requires Linux x86_64.' >&2; exit 1; }
command -v podman >/dev/null || { echo 'Install Podman with your distribution package manager first.' >&2; exit 1; }
[[ -r /dev/kfd && -w /dev/kfd && -d /dev/dri ]] || { echo 'AMD GPU devices are missing or inaccessible. Check the kernel driver and render/video group membership.' >&2; exit 1; }
architecture=${FREEVIDEO_ROCM_ARCH:-}
if [[ -z $architecture ]]; then
    for properties in /sys/class/kfd/kfd/topology/nodes/*/properties; do
        [[ -r $properties ]] || continue
        while read -r key value _; do
            if [[ $key == gfx_target_version && $value =~ ^[0-9]+$ && $value -gt 0 ]]; then
                candidate="gfx$((value / 10000))$(((value / 100) % 100))$((value % 100))"
                if [[ -n $architecture && $architecture != "$candidate" ]]; then
                    echo 'Multiple AMD architectures found. Set FREEVIDEO_ROCM_ARCH explicitly.' >&2; exit 1
                fi
                architecture=$candidate
            fi
        done < "$properties"
    done
fi
[[ $architecture =~ ^gfx[0-9a-f]{3,6}$ ]] || { echo 'Could not detect the AMD architecture. Set FREEVIDEO_ROCM_ARCH (for example gfx1101).' >&2; exit 1; }
image=${FREEVIDEO_ROCM_IMAGE:-localhost/freevideo-rocm:$architecture}
state=${FREEVIDEO_ROCM_STATE:-${XDG_DATA_HOME:-$HOME/.local/share}/freevideo-rocm}
models=${FREEVIDEO_ROCM_MODELS:-$state/models}
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
printf 'AMD architecture: %s\nImage: %s\nState: %s\nModels: %s\n' "$architecture" "$image" "$state" "$models"
podman info --format 'Rootless Podman: {{.Host.Security.Rootless}}'
[[ $command_name != doctor ]] || exit 0
if [[ $command_name == build ]] || ! podman image exists "$image"; then
    podman build --memory=16g --cpu-period=100000 --cpu-quota=800000 --build-arg "GFX_ARCH=$architecture" \
        --file "$repo/containers/rocm/Containerfile" --tag "$image" "$repo"
fi
[[ $command_name != build ]] || exit 0
mkdir -p -- "$state/home" "$state/triton" "$state/inductor" "$models"
state=$(cd -- "$state" && pwd)
models=$(cd -- "$models" && pwd)
run=(podman run --rm --device=/dev/kfd --device=/dev/dri --group-add keep-groups \
    --shm-size=1g --security-opt=no-new-privileges \
    --volume "$state:/state" --volume "$models:/models")
if [[ $command_name == shell ]]; then
    "${run[@]}" -it "$image" bash
elif [[ $command_name == runtime-check ]]; then
    "${run[@]}" "$image" python -m scripts.probe_rocm_runtime
else
    "${run[@]}" "$image" python -m scripts.probe_rocm
fi

"""Whether this computer's graphics card can make a video at all, read before anything is installed.

The first page of a new installation then says what the computer has and what FreeVideo needs, where an installation would
only have ended with it. One question to nvidia-smi and, without it, the system's list of adapters: no torch, no CUDA.
Whatever cannot be read says nothing here, and setup makes its own check as before.
"""
import csv
import re
import subprocess

GiB = 1 << 30
# Below this neither the first page nor setup goes on (capabilities.too_little_gpu_memory reads the same number). What
# FreeVideo recommends is more: 8 GB. A card of 4 GiB of which other programs held 1 GiB made 5 s of 960x544 at the
# fastest and at the light level (peak 2994 MiB, 16 GiB of system memory), so cards sold with 4 GB go on.
SMALLEST_BYTES = int(3.5 * GiB)
LOWEST_CAPABILITY = (8, 0)
KINDS = ('gpu-memory', 'gpu-architecture', 'gpu-vendor')      # failure_details' kinds for the same three


def cards():
    """[(name, compute capability, total bytes)] of every NVIDIA card, 'missing' without nvidia-smi, None when it does not
    answer or names a card without its numbers."""
    from . import subprocess_output
    from .system import nvidia_smi
    try:
        executable = nvidia_smi()
    except Exception:
        return 'missing'
    try:
        text = subprocess_output.output_external(
            [executable, '--query-gpu=name,compute_cap,memory.total', '--format=csv,noheader,nounits'],
            stderr=subprocess.DEVNULL, timeout=10)
        found = []
        for name, capability, memory in csv.reader(text.strip().splitlines()):
            major, minor = map(int, capability.strip().split('.'))
            found.append((re.sub(r'[()\r\n]', '', name).strip(), (major, minor), int(float(memory)) << 20))
        return found or None
    except Exception:
        return None


def unfit(found, adapters=lambda: None):
    """Why no card here can make a video: dict(kind, name, gb), or None when one can or it is not known. `adapters()`: the
    names of the display adapters, asked only without an NVIDIA driver."""
    if found == 'missing':
        from .display_adapters import only_other_vendors
        names = adapters()
        return dict(kind='gpu-vendor', name=names[0], gb=0) if only_other_vendors(names) else None
    if not isinstance(found, list) or not found:
        return None
    supported = [card for card in found if card[1] >= LOWEST_CAPABILITY]
    if not supported:
        return dict(kind='gpu-architecture', name=found[0][0], gb=0)
    name, _, memory = max(supported, key=lambda card: card[2])
    if memory >= SMALLEST_BYTES:
        return None
    return dict(kind='gpu-memory', name=name, gb=max(1, round(memory / GiB)))


def read():
    """What is known of this computer's cards now: unfit's answer, 'fits' when one of them can make a video, None when it
    cannot be told."""
    from .display_adapters import adapters
    found = cards()
    return unfit(found, adapters) or ('fits' if isinstance(found, list) and found else None)

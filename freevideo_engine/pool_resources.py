"""Read-only whole-host admission and conservative standard-prompt envelopes.

No CUDA context, model import, profile change or client-supplied resource claim
is involved. Unsupported graphs use the scheduler's exclusive lane.
"""
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import shutil
import struct

from .admission import Envelope, Held, HostMemory
from .hardware import Hardware, cgroup_memory
from . import model_folder
from .media_request import MAX_LISTED
from .tiers import step_cache_known
from .policy import (BLOCK_BYTES, ENCODER_HOST_BYTES, STEP_CACHES, adaln_extra_bytes, decoder_workspace,
                     resource_budget)
from .preparation import expected_groups
from .system import (HOST_WEIGHT_HEADROOM, residual_host_headroom,
                     system_memory, windows)


def probe_host_memory():
    """Live physical/cgroup headroom and independent Windows commit, less reserves.

    A cgroup is credited with its clean filesystem pages (cgroup_memory's
    reclaimable_available_bytes: dirty, shared and locked pages earn nothing);
    a shared parent cgroup full of reclaimable file cache must not hold a
    request back. Without a cgroup limit, and on Windows and Mac, nothing
    changes. The ledger retains full future peaks against these fresh counters.
    """
    memory = system_memory()
    physical = memory['physical_available_bytes']
    total = memory['total_bytes']
    commit = memory.get('commit_available_bytes')
    if any(type(value) is not int or value < 0 for value in (physical, total)):
        raise ValueError('Invalid physical memory counters')
    if windows() and (type(commit) is not int or commit < 0):
        raise ValueError('Missing Windows commit counter')
    group = cgroup_memory()
    if not group['complete']:
        raise ValueError('Incomplete cgroup memory counters')
    if group['limit_bytes'] is not None:
        total = min(total, group['limit_bytes'])
        physical = min(physical, group.get('reclaimable_available_bytes', group['available_bytes']))
    if commit is not None:
        commit += page_file_growth(memory)
    available = min(physical, commit) if commit is not None else physical
    hardware = Hardware('', (), 0, 0, total, available,
                        system='Windows' if windows() else 'Linux')
    reserve = resource_budget(hardware)['ram_system_reserve_bytes']
    return HostMemory(max(0, physical - reserve),
                      max(0, (commit if commit is not None else physical) - reserve), physical, reserve, commit is not None)


class WorkerMemory:
    """What each card's worker and the processes it started hold now (admission.Held), by its card."""

    def __init__(self, workers):
        self.workers = workers      # () -> {card: process id}, only of workers that run
        self.readers = {}

    def __call__(self):
        found = {}
        for card, pid in self.workers().items():
            try:
                found[card] = self._windows(pid) if windows() else self._linux(pid)
            except (OSError, ValueError, KeyError, TypeError):
                continue        # it gets no credit
        return found

    def _windows(self, pid):
        from .win32 import ProcessMemory
        row = self.readers.setdefault(pid, ProcessMemory()).sample(pid)
        if row['unreadable_memory_pids']:
            raise ValueError('Unreadable worker memory')
        # Graphics memory is charged to a process's commit without being resident; clean pages of mapped weights are
        # resident without being counted as available (win32.ProcessMemory.sample).
        return Held(row['private_working_set_bytes'], row['private_commit_bytes'], row['reclaimable_mapped_bytes'])

    @staticmethod
    def _linux(pid):
        from .ram import _tree
        own = 0
        for each in _tree(pid):
            try:
                rows = Path('/proc/%d/status' % each).read_text(encoding='utf-8').splitlines()
            except OSError:
                continue            # it ended
            own += sum(int(row.split()[1]) * 1024 for row in rows if row.startswith('RssAnon:'))
        # Available memory counts clean file pages already. Memory the graphics driver locks may be missing here: less credit.
        return Held(own, own)


def page_file_growth(memory):
    """How far Windows may still raise its commit limit by itself: half of what the page file can still grow, 0 where that is
    not known. The limit it reports is the present one; it grows the page file as that is reached.

    A system-managed page file grows to three times the memory, and to no more than an eighth of its volume
    (learn.microsoft.com, Introduction to page files). Graphics memory is charged to commit in full without being
    written there, so two 24 GB cards need more than a 64 GB computer usually reports. Half: other programs grow too."""
    limit, total = memory.get('commit_limit_bytes'), memory['total_bytes']
    if type(limit) is not int:
        return 0
    from .host_pressure import _page_file_setting, managed_page_file_drives
    managed, largest = _page_file_setting()
    current = max(0, limit - total)
    if managed:
        # With files on several drives nothing says how much of the present size lies on which: the one with least room counts.
        system, largest = os.environ.get('SystemDrive', 'C:'), None
        for drive in {system if drive == '?:' else drive for drive in managed_page_file_drives()}:
            try:
                volume = shutil.disk_usage(drive + '\\')
            except OSError:
                return 0
            room = min(3 * total, volume.total // 8, current + max(0, volume.free - PAGE_FILE_DISK_SPARE_BYTES))
            largest = room if largest is None else min(largest, room)
    return max(0, (largest or 0) - current) // 2


def _checkpoint_storage(path, expected):
    """Bound mapped input and a rounded storage copy from safetensors metadata.

    Prepared inference weights and the native quantized encoder preserve their
    checkpoint storage dtype; VAE FP16 conversion only shrinks FP32 storage.
    Cold weight preparation/dequantization is outside this model. Round every
    storage to twice its payload: power-of-two allocation rounding is strictly
    below that bound for any partition into tensors or packed dtype planes
    (offload._pin_reservation). This needs no Torch import.
    """
    if path.stat().st_size != expected:
        raise ValueError('Unrecognized model size')
    with path.open('rb') as stream:
        length = struct.unpack('<Q', stream.read(8))[0]
        if not 2 <= length <= min(100_000_000, expected - 8):
            raise ValueError('Invalid safetensors header')
        header = json.loads(stream.read(length))
    expanded = 0
    spans = []
    for name, tensor in header.items():
        if name == '__metadata__':
            continue
        shape = tensor['shape']
        if any(type(n) is not int or n < 0 for n in shape):
            raise ValueError('Invalid tensor shape')
        sizes = dict(F64=8, I64=8, F32=4, I32=4, F16=2, BF16=2, I16=2,
                     F8_E4M3=1, F8_E4M3FN=1, F8_E5M2=1, I8=1, U8=1, BOOL=1)
        if tensor['dtype'] not in sizes:
            raise ValueError('Unsupported model dtype')
        size = math.prod(shape) * sizes[tensor['dtype']]
        begin, end = tensor['data_offsets']
        if (type(begin) is not int or type(end) is not int or begin < 0
                or end - begin != size or end > expected - length - 8):
            raise ValueError('Invalid tensor storage')
        spans.append((begin, end))
        expanded += 2 * size
    cursor = 0
    for begin, end in sorted(spans):
        if begin != cursor:
            raise ValueError('Non-contiguous tensor storage')
        cursor = end
    if cursor != expected - length - 8:
        raise ValueError('Incomplete tensor storage')
    if not expanded:
        raise ValueError('Empty model')
    return expected, expanded


@lru_cache(maxsize=4)
def published_steps(weights):
    """The first-pass step counts whose sampling tables come with the model (8) or are published for these very weights
    (adaln_assets.weight_identity), whatever media the request has."""
    every = {'t2va', 'i2va', 'ref2va_audio', 'ref2va_av'}
    catalog = json.loads(Path(__file__).with_name('prepared_models.json').read_text(encoding='utf-8'))
    found = {}
    for bank in [catalog.get('optional_adaln', {})] + catalog.get('optional_adaln_sets', []):
        for table in bank.get('tables', []):
            if table['identity']['weights'] != weights:
                continue
            found.setdefault(len(table['identity']['timesteps']), set()).add(table.get('task'))
    return frozenset({8} | {steps for steps, tasks in found.items() if tasks >= every})


def usual_steps(inputs):
    return (inputs.get('two_pass', True) and inputs.get('base_steps', 8) == 8 and inputs.get('refine_steps', 3) == 3)


def tables_ready(inputs, weights):
    """Whether a slim model takes this request's steps without the projections it was installed without."""
    return (inputs.get('base_steps', 8) in published_steps(weights)
            and (not inputs.get('two_pass', True) or inputs.get('refine_steps', 3) == 3))


# Longest request one prompt can carry: a 30 s video, the chain planner's first split.
MAX_FRAMES = 721 + 22


class PromptEnvelope:
    """Estimate literal, text-only FreeVideo requests up to the policy reference.

    Count prepared weights, encoder and VAEs' mapped input AND rounded native
    storage. Cold preparation has no whole-task model and stays exclusive.
    The upscaler uses its existing host allowance. Also retain a complete
    prepared transformer and its transfer slots, even when weights are on GPU.
    Sum stage allowances rather than crediting sequential release or shared
    files: resident workers may retain earlier allocations. Startup workers and
    old caches are already charged in the live probe, without attribution credit.
    This intentionally loose upper estimate is not a capacity guarantee.
    """
    def __init__(self, root, devices):
        self.root, self.devices = Path(root), tuple(devices)

    def __call__(self, prompt, extra):
        try:
            return self._estimate(prompt)
        except (OSError, ValueError, KeyError, TypeError, struct.error):
            return None

    def _estimate(self, prompt):
        generators = [node for node in prompt.values() if node.get('class_type') == 'FreeVideoGenerate']
        if len(generators) != 1:
            return None
        node = generators[0]
        media_nodes, assets = set(), []
        for identity, other in prompt.items():
            if other is node:
                continue
            media = other.get('inputs', {})
            if (other.get('class_type') != 'FreeVideoMedia' or set(media) - {'assets'}
                    or not isinstance(media.get('assets', '[]'), str)):
                return None
            rows = json.loads(media.get('assets', '[]'))
            if (not isinstance(rows, list) or len(rows) > MAX_LISTED
                    or any(not isinstance(row, dict) or not isinstance(row.get('file'), str) for row in rows)):
                return None
            assets += [row for row in rows if row.get('enabled', True) is True]
            media_nodes.add(identity)
        inputs = dict(node['inputs'])
        link = inputs.get('media')
        if isinstance(link, list) and len(link) == 2 and link[0] in media_nodes and link[1] == 0:
            del inputs['media']
        elif link is not None or media_nodes:
            return None
        allowed = {'text', 'width', 'height', 'seconds', 'seed', 'two_pass', 'base_steps',
                   'refine_steps', 'force_regenerate', 'preview', 'frames', 'step_cache',
                   'upscale_factor', 'refine_from', 'continue_from', 'first_frame_reference',
                   'voice_reference', 'hide_tail', 'allow_empty_prompt', 'upscale_from'}
        if (set(inputs) - allowed or any(isinstance(v, (list, dict)) for v in inputs.values())
                or inputs.get('refine_from') or inputs.get('upscale_from')
                or inputs.get('step_cache', 'none') not in ('none', *STEP_CACHES) and not step_cache_known(inputs['step_cache'])):
            return None
        # What a step cache keeps is as large as the latents, or lies on the card (policy.choose reserves it there).
        step_cache = inputs.get('step_cache', 'none')
        # A run sent again goes on from its finished steps (stopped_run), except these, which would start over.
        goes_on = not any(inputs.get(name) for name in ('preview', 'force_regenerate', 'continue_from'))
        from .geometry import geometry
        canvas = geometry(inputs.get('width', 1344), inputs.get('height', 768),
                          frames=inputs['frames'] if inputs.get('frames') else None,
                          seconds=None if inputs.get('frames') else inputs.get('seconds', 10.))
        if (canvas['width'] * canvas['height'] > 1920 * 1088 or canvas['frames'] > MAX_FRAMES):
            return None
        machine = json.loads((self.root / 'machine.json').read_text(encoding='utf-8'))
        manifest = json.loads(Path(__file__).with_name('model_files.json').read_text(encoding='utf-8'))
        encoder = 'text_encoders/' + machine['encoder']
        if encoder not in {row['file'] for row in manifest} or not self.devices:
            return None
        # A request that names no model may still be made with other weights than the installation's own. What those hold
        # was not measured with attached media or other step counts.
        from .chosen_model import usual
        if (assets or not usual_steps(inputs)) and usual(machine) != ('', ''):
            return None
        if not machine.get('cache'):
            return None             # made with a model beside, which was not measured here
        cache = Path(machine['cache'])
        prepared_manifest = json.loads((cache / 'manifest.json').read_text(encoding='utf-8'))
        if prepared_manifest.get('online_lora'):
            return None
        groups = list(prepared_manifest['groups'])
        from .adaln_assets import SLIM_FORMATS, projection_groups, validate_catalog, weight_identity
        slim = prepared_manifest.get('format') in SLIM_FORMATS
        catalog = groups + projection_groups(prepared_manifest) if slim else groups
        if (prepared_manifest.get('precision', 'bf16') not in ('fp8', 'int8', 'bf16')
                or sorted(row['group'] for row in catalog) != expected_groups(Path(machine['base']))):
            return None
        if slim:
            # The step counts with published tables take the same host memory as 8
            # (measured with 16, 20 and 32 steps, in one pass and in two). Others
            # restore the omitted projections, whose peak is not described here.
            if not tables_ready(inputs, weight_identity(prepared_manifest)):
                return None
            groups += [row for row, _ in validate_catalog(prepared_manifest,
                       len(projection_groups(prepared_manifest)))]
        # A weight file that is made of two others when it is read (model_folder) counts as those two.
        known = model_folder.shared(cache)
        two = {row['file']: model_folder.held(cache, row['file'], known) for row in groups} if known else {}
        files = [(cache / row['file'], row['bytes']) for row in groups if not two.get(row['file'])]
        if any(not path.resolve().is_relative_to(cache.resolve()) for path, _ in files):
            return None
        files += {path: size for rows in two.values() for path, size, _ in rows}.items()        # the change is one file for all of them
        for row in manifest:
            name = Path(row['file'])
            if row['file'] == encoder:
                path = Path(machine.get('encoder_model_root') or machine['model_root']) / name
            elif name.suffix == '.safetensors' and name.parts[:2] in (
                    ('h3-base', 'vae'), ('h3-base', 'audio_vae')):
                path = Path(machine['base']).joinpath(*name.parts[1:])
                # The decoder's shards as the installation reads them: an FP16 shard once it is there (and the FP32 one
                # it replaced, if still on the disk, is not read), the FP32 one before (vae_files).
                if row['file'].endswith('.fp16.safetensors') and not path.is_file():
                    continue
                if row.get('superseded_by') and Path(machine['base']).joinpath(*Path(row['superseded_by']).parts[1:]).is_file():
                    continue
            else:
                continue
            files.append((path, row['bytes']))
        mapped = expanded = 0
        for path, size in files:
            raw, copy = _checkpoint_storage(path, size)
            mapped += raw
            expanded += copy
        # The retained model and its pinning copy are counted above. Two extra
        # transfer slots follow offload's maximum prefetch depth, at policy's
        # complete-block size even when the actual offloaded layer is smaller.
        slot = max(BLOCK_BYTES, max(row['bytes'] for row in prepared_manifest['groups']
                                   if row['group'].startswith('blocks/')))
        prepared = 2 * (1 << (slot - 1).bit_length())
        residual = residual_host_headroom(canvas)
        output = canvas['width'] * canvas['height'] * canvas['frames'] * 3
        from .two_pass import UPSCALER_HOST_BYTES, render_size
        if render_size(canvas['width'], canvas['height']) is not None:
            return None
        workspace = (HOST_WEIGHT_HEADROOM + ENCODER_HOST_BYTES + residual
                     + decoder_workspace(canvas) + 3 * output
                     + UPSCALER_HOST_BYTES + adaln_extra_bytes(canvas))
        # Every picture, clip or sound keeps a full set of decoded frames and may add
        # a reference residual of its own. A continued part also decodes its overlap.
        from .comfy_assets import media_kind
        stills = 0
        for row in assets:
            kind = media_kind(row['file'])
            stills += kind == 'image'
            workspace += output + (0 if kind == 'audio' else residual) + (2 * output if kind == 'video' else 0)
        if inputs.get('continue_from'):
            workspace += output
        # Charge every private/workspace byte as potentially pinned, including
        # attention readouts and decoder/encoder transfer buffers.
        pinned = expanded + prepared + workspace
        host = mapped + expanded + prepared + workspace
        # Commit excludes pinned storage, which AdmissionLedger charges once.
        # Reserve the full device capacity for future WDDM allocation, following
        # runtime.gpu_commit_reserve, with no credit for already reserved VRAM.
        gpu_commit = max(device.total_bytes for device in self.devices) if windows() else 0
        if len(self.devices) >= 2:
            # The measured private peak is for the reference request; larger canvases,
            # attached media and continuations add what the workspace estimate adds.
            reference = geometry(1344, 768, frames=243)
            reference_workspace = (HOST_WEIGHT_HEADROOM + ENCODER_HOST_BYTES + residual_host_headroom(reference)
                                   + decoder_workspace(reference) + 3 * (1344 * 768 * 243 * 3)
                                   + UPSCALER_HOST_BYTES + adaln_extra_bytes(reference))
            # A still has one frame, and the same films with and without pictures held the same (4.9-6.1 and 4.7-6.6 GiB).
            workspace -= stills * int((output + residual) * (1 - min(1, 8 / canvas['frames'])))
            clips = len(assets) - stills + bool(inputs.get('continue_from'))
            return multi_gpu_envelope(self.devices, gpu_commit, max(0, workspace - reference_workspace),
                planned_pinned_bytes(self.devices, dict(canvas, step_cache=step_cache) if step_cache != 'none' else canvas,
                                     prepared_manifest.get('precision'), stills, clips), goes_on)
        return Envelope(host, host - pinned + gpu_commit, pinned)


GIB = 1 << 30
# Two or more GPUs: measured per-task host use of one resident worker. Private
# anonymous memory peaked at 6.4 GiB on the largest admitted request, and at 3.3-4.9 GiB
# in 69 films of a 24 GB card at 1344x768 (what cannot be reclaimed, less the locked weights).
# A film's whole footprint reads higher, 20-23 GiB: the rest is mapped weight files, which
# are reclaimable and which two workers share.
# Locked weights follow the placement (planned_pinned_bytes): 8 GiB on Linux and 17-20 GiB on Windows
# for the same request on a 24 GB card. The figures below are the least that is assumed.
PRIVATE_TASK_BYTES = int(7.5 * GIB)
MAPPED_ONCE_BYTES = GIB // 2
PINNED_SMALL_CARD_BYTES = 17 * GIB
PINNED_LARGE_CARD_BYTES = 9 * GIB
SMALL_CARD_LIMIT_BYTES = 20 * GIB
# The planner never locks more weights than this (policy.choose).
PINNED_MOST_BYTES = 22_000_000_000
# What the desktop and other programs keep of a card: less room there means more weights in memory.
CARD_IN_USE_BYTES = 3 * GIB // 2
# A page file is not counted on for the last of the disk.
PAGE_FILE_DISK_SPARE_BYTES = 20 * GIB
multi_gpu_calls = 0


def planned_pinned_bytes(devices, canvas, precision, stills=0, clips=0):
    """The weights a request keeps locked in memory on the card that needs the most, as the planner places it on a computer
    with memory to spare. A picture is counted as one latent frame, a clip or sound as the length of the video."""
    from .policy import ResourceBudgetError, choose
    frames = stills + clips * canvas['latent_frames']
    canvas = dict(canvas, task='ref2va_av' if frames else 't2va',
                  reference_video_tokens=frames * math.ceil(canvas['video_tokens'] / canvas['latent_frames']))
    most = 0
    for total, capability in {(device.total_bytes, tuple(device.capability)) for device in devices}:
        backend = 'torch-flash' if capability[0] == 10 else 'sage2'
        hardware = Hardware('', capability, total, total - CARD_IN_USE_BYTES, 256 * GIB, 240 * GIB,
                            system='Windows' if windows() else 'Linux')
        try:
            plan = choose(hardware, canvas=canvas, attention=backend + '/' + backend, available_backends={backend},
                          precision='int8' if precision == 'int8' else 'fp8')
        except ResourceBudgetError:
            return PINNED_MOST_BYTES   # placed in a way of its own; all weights at most
        most = max(most, int(plan.engine['pin_host_gb'] * 1e9))
    return most


def multi_gpu_envelope(devices, gpu_commit, extra_private=0, planned_pinned=0, goes_on=False):
    """goes_on: a run that is stopped goes on where it was, so it may be tried with fewer weights locked."""
    global multi_gpu_calls
    multi_gpu_calls += 1
    smallest = min(device.total_bytes for device in devices)
    pinned = max(planned_pinned, PINNED_SMALL_CARD_BYTES if smallest < SMALL_CARD_LIMIT_BYTES else PINNED_LARGE_CARD_BYTES)
    host = PRIVATE_TASK_BYTES + extra_private + MAPPED_ONCE_BYTES + pinned
    return Envelope(host, host - pinned + gpu_commit, pinned, pinned if goes_on else 0)

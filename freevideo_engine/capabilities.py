"""Static, CPU-only admission and whole-request estimates from saved facts.

No hardware probing, model imports or report IO. Admission uses saved local
occupancy or a default baseline, with the planner's reserves; it is not a
guarantee of physical capacity.
"""
import hashlib
import json
import math
from statistics import median
from types import SimpleNamespace

from .effort_forecast import positive, stage_forecast
from .geometry import LONGEST_SIDE, geometry
from .hardware import GiB, Hardware
from .media_encoding import SHORTEST_CLIP_FRAMES, reference_frames, reference_size
from .media_request import MAX_REFERENCES, TASKS
from .policy import (BLOCK_BYTES, TABLE_ROOM, ResourceBudgetError, adaln_extra_bytes, choose, choose_or_try, fast_host_bytes,
                     residual_host_headroom, unified_memory)
from .stage_estimate import STAGES, _params, gpu_key, predict_prior
from .system import weight_cache_headroom
from .two_pass import first_pass_policy, level_steps, plan as sampling_plan
from . import tiers as quality_tiers

# Shared by all queries, including the default summary; parity with the editor
# is checked in test_capabilities (JS uses positive Math.round, not bankers' rounding).
SIZE_PRESETS = (.5, .75, .98, 1., 1.5, 2.)
TIERS = {name: (tier['steps'], tier['two_pass']) for name, tier in quality_tiers.TIERS.items()}
PLAN_NAMES = {'-1': 'refused', '0': 'normal', '1': 'slower_streaming',
              '2': 'admitted_tight_memory'}
# The fastest mode (fast_mode 'fast2'): one pass of two steps, decoded by the adapter's pixel head. It is not one of the
# quality levels (`tiers`), so every reader of those keeps its four levels; `fast_mode` carries its own rows.
FAST2_STEPS = 2


# A Mac is offered the fastest mode from this much unified memory: on 8 GB its admission left 0.12 GiB, so a request
# would run out of memory first and then start over with the slowest partitions.
MAC_FAST_RAM_FLOOR = 16 * GiB


def _fast_mode_listing(machine):
    """Whether this machine is offered the fastest mode at all, and why not: the adapter replaces int8 layers, so the
    int8 model is needed, on NVIDIA's CUDA build or on a Mac (M5 and newer run those layers as int8, earlier Apple chips
    read them as BF16) with at least MAC_FAST_RAM_FLOOR of unified memory."""
    if machine['mac']:
        if machine['precision'] != 'int8':
            return dict(listed=False, unlisted_reason='engine')
        if machine['ram'] < MAC_FAST_RAM_FLOOR:
            return dict(listed=False, unlisted_reason='memory')
        return dict(listed=True, unlisted_reason=None)
    if machine.get('other_weights'):        # the adapter belongs to the first INT8 model (chosen_model.is_own)
        return dict(listed=False, unlisted_reason='engine')
    # Setup's vendor first, then the torch build (a ROCm build passes the capability check but saves no CUDA version);
    # a record without either is told by the card's name. Older NVIDIA drivers name a card without the vendor
    # ("GeForce RTX 3090"), so the name rules out AMD's words rather than asking for NVIDIA's.
    name = str(machine['name']).casefold()
    if (machine['cap'] is None or machine.get('vendor') not in (None, 'nvidia') or machine.get('cuda_missing')
            or any(word in name for word in ('amd', 'radeon', 'instinct'))):
        return dict(listed=False, unlisted_reason='gpu')
    if machine['precision'] != 'int8':
        # An FP8 installation: where the launcher offers the int8 model (model_upgrade.offer, read by the page's server
        # as model_switch), the page shows the fastest mode as unavailable and points there, with the launcher's own
        # download size and, on cards where FP8 is the faster arithmetic (purpose 'fast-level'), that cost too.
        switch = machine.get('model_switch')
        if switch:
            listing = dict(listed=False, unlisted_reason='engine', needs='int8_model', download_bytes=switch['download_bytes'],
                           int8_slower=switch['purpose'] == 'fast-level')
            if switch.get('fast_bytes'):
                listing['fast_bytes'] = switch['fast_bytes']
            return listing
        return dict(listed=False, unlisted_reason='engine')
    return dict(listed=True, unlisted_reason=None)


def _model_switch(value):
    """The launcher's offer of the int8 model as the page's server read it, or None when nothing is offered."""
    if (not isinstance(value, dict) or value.get('status') not in ('available', 'low-disk')
            or value.get('purpose') not in ('faster', 'fast-level') or type(value.get('download_bytes')) is not int
            or value['download_bytes'] < 0):
        return None
    fast = value.get('fast_bytes')
    return dict(status=value['status'], purpose=value['purpose'], download_bytes=value['download_bytes'],
                fast_bytes=fast if type(fast) is int and fast > 0 else 0)
# WholeVideoProgress.for_request starts an ordinary new-prompt request with
# these flags. Unobserved encoder/model residency stays cold; compilation is
# unknown (the prior's half-cold default), even later in the same session.
TYPICAL_FLAGS = dict(encode_cached=None)
IDLE_IN_USE = {'Windows': {'vram': int(1.2 * GiB), 'ram': 0},
               'Linux': {'vram': int(1.2 * GiB), 'ram': 0},
               'Darwin': {'vram': 0, 'ram': 0}}
UNAVAILABLE = {'version': 1, 'status': 'unavailable'}


# A still guide's normalized row: no picture size of its own, one canvas grid on every size row.
GUIDE = ('guide', None, None, None, None)


def normalize_references(task, references=None):
    """Panel metadata, never tokens or file identities; immutable cache key.

    None means the smallest layout for the task, with canvas-sized stills
    and output-length clips. An explicit list describes every reference.
    """
    if task not in TASKS:
        raise ValueError('Unsupported task.')
    if references is None:
        return None
    # The keyframes are not references: each only needs a frame of its own.
    if not isinstance(references, list) or task != 'fl2va' and sum(
            not (isinstance(row, dict) and row.get('kind') == 'image' and row.get('guide') is True) for row in references) > MAX_REFERENCES:
        raise ValueError('Use at most 32 reference items.')
    rows = []
    for row in references:
        if not isinstance(row, dict):
            raise ValueError('Invalid reference metadata.')
        kind = row.get('kind')
        if kind == 'image' and row.get('guide') is True:
            # A keyframe next to references: a still guide of the canvas size, counted on each size row.
            if set(row) != {'kind', 'guide'}:
                raise ValueError('A still guide takes the canvas size; give no width or height.')
            rows.append(GUIDE)
            continue
        if row.get('unsized') is True:
            # The page does not know this item's size or length (a library picture or voice clip): count the
            # largest one the canvas allows, so the time never falls short of a longer clip or a bigger picture.
            if kind not in ('image', 'video', 'audio') or set(row) != {'kind', 'unsized'}:
                raise ValueError('An unsized reference takes only its kind.')
            rows.append((kind, None, None, None, None))
            continue
        allowed = {'kind', 'seconds', 'use'} if kind == 'audio' else {'kind', 'width', 'height'}
        if kind == 'video':
            allowed |= {'seconds', 'audio_seconds', 'guide'}
        if kind not in ('image', 'video', 'audio') or set(row) - allowed:
            raise ValueError('Unsupported reference metadata.')
        width = height = seconds = audio = None
        if kind != 'audio':
            width, height = row.get('width'), row.get('height')
            if any(type(n) is not int or not 1 <= n <= 65536 for n in (width, height)):
                raise ValueError('Specify the original reference width and height.')
        if kind != 'image':
            seconds = row.get('seconds')
            if not positive(seconds):
                raise ValueError('Specify positive finite reference seconds.')
            if kind == 'audio' and seconds < 1 / 32000:
                raise ValueError('Reference audio is empty after normalization.')
        if 'guide' in row:
            # A guide clip is packed as a silent video reference (same rows and
            # patches; only the time coordinates differ), so it keeps the plain
            # video tuple and history matching counts it as reference video tokens.
            if type(row['guide']) is not bool or 'audio_seconds' in row:
                raise ValueError('A guide clip is a silent video reference.')
        if 'audio_seconds' in row:
            audio = row['audio_seconds']
            if not positive(audio):
                raise ValueError('Specify positive finite soundtrack seconds, or omit it for silent video.')
            if audio < 1 / 32000:
                raise ValueError('Reference audio is empty after normalization.')
        from .original_audio import fields, AudioUseError, MAX_SECONDS
        use = fields(row)
        if use:
            if seconds < 1.625:
                raise AudioUseError('audio_original_short')
            if seconds > MAX_SECONDS:
                raise AudioUseError('audio_original_long')
        rows.append((kind, width, height, seconds, audio) + (('original',) if use else ()))
    if rows and all(row == GUIDE for row in rows):
        raise ValueError('Still guides go with references; keyframes alone have their own task.')
    if sum(len(row) == 6 for row in rows) > 1:
        raise AudioUseError('audio_original_multiple')
    visual = any(r[0] != 'audio' for r in rows)
    audio = any(r[0] == 'audio' or r[4] is not None for r in rows)
    expected = 'ref2va_av' if visual and audio else 'ref2va_audio' if audio else 'ref2va' if visual else None
    if task == 'fl2va' and rows:
        # Rows of a first/last-frame request describe its middle keyframes: stills of the canvas size.
        if any(r[0] != 'image' for r in rows):
            raise ValueError('A first and last frame request takes middle keyframe images only.')
    elif (task.startswith('ref2va') and task != expected) or (not task.startswith('ref2va') and rows):
        raise ValueError('Reference modalities must match the task; keyframes and references cannot be mixed.')
    return tuple(rows)


def reference_parameters(references):
    """JSON form of a normalized cache key, also used in notifications."""
    if references is None:
        return None
    return [{'kind': 'image', 'guide': True} if row == GUIDE else
            {'kind': row[0], 'unsized': True} if row[0] != 'guide' and row[1:5] == (None,) * 4 else
            {k: v for k, v in zip(('kind', 'width', 'height', 'seconds', 'audio_seconds', 'use'), row) if v is not None}
            for row in references]


def valid_reference_rows(value):
    return (isinstance(value, dict) and set(value) == {'video', 'audio'}
            and all(type(value[k]) is int and value[k] >= 0 for k in ('video', 'audio')))


def _material(canvas, task, references):
    """Mirror raw-media normalization with scalar facts only.

    Still encoding is one legacy media unit (= 5 reference seconds). Clip
    units use the actual retained duration, including a soundtrack encoder.
    Metadata duration assumes a continuous 24 fps normalized timeline.
    """
    patch = (canvas['height'] // 32) * (canvas['width'] // 32)
    if task in ('t2va', 'i2va', 'l2va', 'fl2va'):
        count = {'t2va': 0, 'i2va': 1, 'l2va': 1, 'fl2va': 2}[task] + (len(references) if task == 'fl2va' and references else 0)
        return dict(video=count * patch, audio=0), 5. * count
    if references is None:
        seconds = canvas['frames'] / 24.
        references = (('image', canvas['width'], canvas['height'], None, None),) if task == 'ref2va' else (
            ('audio', None, None, seconds, None),) if task == 'ref2va_audio' else (
            ('video', canvas['width'], canvas['height'], seconds, seconds),)
    video_rows = audio_rows = 0
    duration = 0.
    limit = reference_frames(canvas)
    for row in references:
        if row == GUIDE:
            # Cropped to the canvas and encoded like a still (media_encoding.reference_load).
            video_rows += patch
            duration += 5.
            continue
        kind, width, height, seconds, soundtrack = row[:5]
        if width is None and seconds is None and soundtrack is None and len(row) == 5:
            # Unsized (normalize_references): the canvas-sized picture, the output-length clip or voice.
            width, height = (canvas['width'], canvas['height']) if kind != 'audio' else (None, None)
            seconds = None if kind == 'image' else canvas['frames'] / 24.
            soundtrack = None
        if len(row) == 6:
            # Original audio occupies the existing target rows. Keep all
            # ordinary model/decoder budgets, without duplicating the track.
            duration += seconds
            continue
        if kind != 'audio':
            width, height = reference_size(width, height, canvas)
            patches = (width // 32) * (height // 32)
            if kind == 'image':
                video_rows += patches
                duration += 5.
            else:
                frames = max(SHORTEST_CLIP_FRAMES, min(limit, math.ceil(min(seconds, 15.) * 24)))
                frames -= (frames - 5) % 17
                video_rows += ((frames - 5) // 17 * 5 + 2) * patches
                duration += frames / 24.
        audio_seconds = seconds if kind == 'audio' else soundtrack
        if audio_seconds is not None:
            used = min(audio_seconds, limit / 24.)
            samples = int(used * 32000)
            if samples < 1:
                raise ValueError('Reference audio is empty after normalization.')
            audio_rows += 2 * ((samples + 799) // 800)
            duration += samples / 32000.
    return dict(video=video_rows, audio=audio_rows), duration


def content_revision(response):
    content = {k: v for k, v in response.items() if k != 'revision'}
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()[:12]


def sizes_for(aspect='16:9', size=None):
    if size is not None:
        width, height = size
        if any(type(n) is not int for n in size):
            raise ValueError('Use integer dimensions.')
        geometry(width, height)
        return [{'pixels': width * height / 1024**2, 'width': width, 'height': height}]
    try:
        a, b = (float(n) for n in aspect.split(':'))
        if not positive(a) or not positive(b):
            raise ValueError
        ratio = a / b
        result, seen = [], set()
        for pixels in SIZE_PRESETS:
            width, height = (32 * math.floor(math.sqrt(pixels * 1024**2 * r) / 32 + .5)
                             for r in (ratio, 1 / ratio))
            if not 256 <= width <= LONGEST_SIDE or not 256 <= height <= LONGEST_SIDE:
                raise ValueError
            if (width, height) not in seen:
                result.append(dict(pixels=pixels, width=width, height=height))
                seen.add((width, height))
        return result
    except (ValueError, TypeError, AttributeError, OverflowError, ZeroDivisionError) as error:
        raise ValueError('Use a positive width:height aspect with supported dimensions.') from error


def _machine(machine, in_use=None):
    """Normalize physical totals; configured budget caps are not device totals."""
    if not isinstance(machine, dict):
        return None
    observed = machine.get('hardware') or {}
    device = machine.get('device_identity') or {}
    if not isinstance(observed, dict) or not isinstance(device, dict):
        return None
    name = observed.get('gpu_name') or machine.get('gpu_name') or device.get('name')
    system = observed.get('system') or machine.get('system')
    mac = machine.get('device_backend') == 'mps' or device.get('backend') == 'mps'
    ram = observed.get('ram_total') or device.get('unified_ram_bytes')
    vram = ram if mac else observed.get('vram_total')
    cap = observed.get('capability')
    if (not isinstance(name, str) or not name.strip() or system not in ('Windows', 'Linux', 'Darwin')
            or not positive(ram) or not positive(vram)):
        return None
    if mac:
        if system != 'Darwin' or not name.startswith('Apple '):
            return None
    elif (not isinstance(cap, (list, tuple)) or len(cap) != 2
          or any(type(n) is not int for n in cap) or cap[0] < 8 or not 0 <= cap[1] <= 9):
        return None
    # Setup records the prepared variant (for example 'int8_convrot'); planning takes its family.
    saved = machine.get('prepared_format', 'int8')
    precision = next((p for p in ('int8', 'fp8') if isinstance(saved, str) and saved.startswith(p)), None)
    if precision is None:
        return None
    # Only use an already saved Metal observation, never create a Metal device.
    metal = observed.get('metal_recommended_working_set_bytes')
    if metal is not None and not positive(metal):
        return None
    idle = IDLE_IN_USE[system] if in_use is None else in_use
    if not isinstance(idle, dict) or any(type(idle.get(k)) is not int or idle[k] < 0 for k in ('vram', 'ram')):
        raise ValueError('Use nonnegative byte counts for vram and ram in use.')
    idle = {k: idle[k] for k in ('vram', 'ram')}
    if mac:
        idle = dict(IDLE_IN_USE['Darwin'])  # Preserve the unified-memory path.
    return dict(name=name, system=system, mac=mac, ram=int(ram), vram=int(vram),
                vram_free=max(0, int(vram) - idle['vram']),
                ram_available=max(0, int(ram) - idle['ram']), idle_in_use=idle,
                cap=tuple(cap) if not mac else None, precision=precision,
                metal=int(metal) if metal is not None else None,
                compile_owed=machine.get('compile_owed') is True and not mac,
                # Setup's vendor, and whether the saved torch build is a CUDA one: a ROCm build saves no CUDA version.
                # A record from before either was saved has neither, and is judged by the card's name as before.
                vendor=str(machine['gpu_vendor']).casefold() if machine.get('gpu_vendor') else None,
                cuda_missing='cuda_version' in observed and not observed['cuda_version'],
                model_switch=None if mac or precision == 'int8' else _model_switch(machine.get('model_switch')),
                # The first Fast request still prepares the adapter (comfy_capabilities reads it; fast_tier.setup_owed).
                fast_setup_owed=machine.get('fast_setup_owed') is True,
                other_weights=machine.get('other_weights') is True,
                **({'usual': machine['usual']} if isinstance(machine.get('usual'), dict) else {}))


def _request(width, height, frames, steps, two_pass, task='t2va', refine=3,
             references=None, reference_rows=None, upscale=2, fast_mode=None, made_for=None):
    """Scalar request shared by admission and offline, recorded-row reviews."""
    from .two_pass import render_canvas
    canvas = dict(render_canvas(geometry(width, height, frames=frames))[0], task=task, steps=steps)
    if fast_mode == 'fast2':
        canvas['fast_mode'] = fast_mode
    if reference_rows is not None:
        if not valid_reference_rows(reference_rows):
            raise ValueError('Invalid recorded reference rows.')
        rows, duration = reference_rows, None  # History cannot describe media encoding units.
    else:
        rows, duration = _material(canvas, task, references)
    if task != 't2va' or rows['video'] or rows['audio']:
        canvas.update(reference_video_tokens=rows['video'], reference_audio_tokens=rows['audio'])
        if duration is not None:
            canvas['reference_seconds'] = duration
    sampling = sampling_plan(canvas, two_pass, task, base_steps=steps, refine_steps=refine, scale=upscale, made_for=made_for)
    # A small canvas runs in one pass even with two-pass on; follow the plan.
    request = dict(canvas, base_steps=steps, refine_steps=sampling['refine_steps'],
                   two_pass=sampling['enabled'], flow='full',
                   sampling_geometry={k: sampling[k] for k in ('first', 'second') if sampling[k]})
    if sampling.get('scale', 2) != 2:
        request['upscale_factor'] = sampling['scale']
    return canvas, sampling, request


def too_little_gpu_memory(hardware, system=None):
    """Whether setup stops at this NVIDIA card's graphics memory: the first page's line (graphics_card.SMALLEST_BYTES), so
    that the two never disagree.

    `hardware` is setup's snapshot (Hardware.to_dict). A card whose numbers cannot be read says False: the other checks
    (architecture, driver) give their own reason."""
    from .graphics_card import SMALLEST_BYTES
    if not isinstance(hardware, dict) or not positive(hardware.get('vram_total')):
        return False
    machine = _machine(dict(system=system or hardware.get('system'), prepared_format='int8', gpu_uuid='setup',
                            hardware=dict(hardware, capability=list(hardware.get('capability') or ()))))
    return machine is not None and machine['vram'] < SMALLEST_BYTES


def _file_cache_holds(hardware, ram_budget, engine, canvas):
    """Whether RAM keeps the blocks the GPU does not hold, where the plan locks none of them on purpose.

    Where the GPU's memory is a part of system memory, a locked copy is never planned (policy.unified_memory), so the locked
    bytes say nothing about RAM there: the blocks are read through the file cache, and the drive is read again at each step
    only when they do not fit in it. Linux counts both sides as one pool, whose free part the GPU's own share still has to
    come out of; there the answer stays no.
    """
    if hardware.system != 'Windows' or not unified_memory(hardware):
        return False
    working = weight_cache_headroom(system=hardware.system, streamed=True, cpu_outputs=engine['attention_cpu_outputs'],
                                    canvas=canvas)
    # What the planner counts beside the weights as well.
    working += residual_host_headroom(canvas) if engine['residual_offload'] else 0
    working += fast_host_bytes(canvas) + max(0, adaln_extra_bytes(canvas) - TABLE_ROOM)
    return (50 - engine['resident_blocks']) * BLOCK_BYTES + working <= ram_budget


def _place(hardware, *, trial=False, **options):
    """The planner's placement. trial: below a measured estimate of the card's working set, the leanest one, as the generation
    does (generate.automatic_profile), so that the page offers what the generation accepts."""
    return choose_or_try(hardware, may_try=lambda refusal: trial, planner=choose, **options)[0]


USUAL = object()        # `made_for` and `lora` of a request that names no model; None is said of the installation's own


def _admit(machine, width, height, frames, steps, two_pass, task='t2va', refine=3,
           references=None, reference_rows=None, step_cache=None, upscale=2, fast_mode=None, made_for=USUAL, lora=USUAL,
           chunks=None, any_first=False):
    """Admission of one request; `step_cache` asks the planner for a first-pass cache. `chunks`, a list, takes each pass's
    sizes that decide the rounding of the finished video, and whether it reads its next block ahead.

    The request carries the cache the planner keeps (on Mac only the audio-video EasyCache), so its
    estimate and history follow what the engine will actually run. In the same way it carries the acceleration LoRA
    of the usual model (chosen_model.usual_runs), which every mode but the fastest is made with, unless another is said.
    `any_first`: the two passes of a level that a person made, whatever its first-pass count (two_pass.level_steps).
    """
    usual = machine.get('usual') or {} if fast_mode in (None, 'none') else {}
    made_for, lora = (usual.get(key) if said is USUAL else said for key, said in (('made_for', made_for), ('lora', lora)))
    counted = made_for if lora else level_steps(made_for, steps, any_first)
    canvas, sampling, request = _request(width, height, frames, steps, two_pass, task, refine,
                                         references, reference_rows, upscale, fast_mode, counted)
    if counted != made_for and request['two_pass']:
        request['made_for'] = counted       # as its runs say it
    if lora:
        request['lora'] = lora
    rows = dict(video=canvas.get('reference_video_tokens', 0), audio=canvas.get('reference_audio_tokens', 0))
    try:
        if machine['mac']:
            from .macos_generate import policy as mac_policy
            from .macos_compute import request_admission, plan as mac_plan
            resource = mac_policy(SimpleNamespace(), dict(total_bytes=machine['ram'],
                                                         available_bytes=machine['ram']))
            admission = request_admission(resource, sampling, working_set_bytes=machine['metal'], fast_mode=fast_mode)
            if admission['state'] == 'refuse':
                return None, -1, 'memory'
            from .macos_compute import fast_budget
            plans = [mac_plan(fast_budget(min(resource['allocator_bytes'], machine['metal'] or resource['allocator_bytes']), fast_mode),
                              geometry(**g)['video_tokens'] + 1024 + rows['video'] + rows['audio'],
                              frames=geometry(**g)['latent_frames'], allow_bounded=True)
                     for g in (sampling['first'], sampling['second'] or sampling['first'])]
            request.update(pass1_resident_blocks=plans[0]['retained_layers'],
                           pass2_resident_blocks=plans[1]['retained_layers'])
            if step_cache == 'easycache-av':
                request['step_cache'] = step_cache
            code = 0 if all(p['retained_layers'] == 50 for p in plans) else 1
            if admission['state'] == 'tight':
                code = 2
            return request, code, None
        hardware = Hardware(machine['name'], machine['cap'], machine['vram'], machine['vram_free'],
                            machine['ram'], machine['ram_available'], system=machine['system'])
        # SageAttention 2 has no sm100 kernels (data-centre Blackwell); those cards run torch-flash.
        backend = 'torch-flash' if machine['cap'][0] == 10 else 'sage2'
        options = dict(precision=machine['precision'], attention=backend + '/' + backend, available_backends={backend})
        trial = fast_mode == 'fast2'
        _place(hardware, trial=trial, canvas=canvas, stage='encoding', **options)
        final = _place(hardware, trial=trial, canvas=dict(canvas, step_cache=step_cache) if step_cache else canvas, **options)
        if final.engine.get('step_cache'):
            request['step_cache'] = final.engine['step_cache']
        first = first_pass_policy(final.legacy_profile(), canvas, sampling)
        engines = [first['profile']['engine'] if first else final.engine, final.engine]
        # A block given for the second transfer slot is still counted for the estimate (Policy.estimate_resident_blocks).
        estimated = [(first['profile']['policy'] if first else final.to_dict()).get('estimate_resident_blocks'),
                     final.estimate_resident_blocks]
        request.update(pass1_resident_blocks=engines[0]['resident_blocks'] if estimated[0] is None else estimated[0],
                       pass2_resident_blocks=final.engine['resident_blocks'] if estimated[1] is None else estimated[1],
                       decoder_resident_blocks=final.decoder['resident_blocks'],
                       decoder_offload=final.decoder['offload'])
        if chunks is not None:
            chunks += [(engine.get('head_chunk'), engine.get('projection_chunk'), bool(engine.get('prefetch'))) for engine in engines]
        disk_risk = any(e['stream_weights'] and e['pin_host_gb'] * 1e9 + 1e6
                        < (50 - e['resident_blocks']) * BLOCK_BYTES
                        and not _file_cache_holds(hardware, final.ram_budget_bytes, e, canvas) for e in engines)
        transfers = any(e['residual_offload'] or e['attention_cpu_outputs'] for e in engines)
        # The third value names what made a slow plan slow: host RAM (weights stream from disk) or GPU memory.
        return request, int(disk_risk or transfers), 'memory' if disk_risk else 'gpu_memory' if transfers else None
    except ResourceBudgetError as error:
        # One field cannot encode both failures: prefer the system RAM limit.
        if 'ram' in error.details['insufficient']:
            return None, -1, 'memory'
        # The fast mode's sampling fits and its pixel head does not: the ways out differ from a sampling shortfall.
        return None, -1, 'decode_gpu_memory' if error.details.get('gpu_requirement') == 'fast_mode_decode' else 'gpu_memory'
    except MemoryError:
        return None, -1, 'memory'


def _forecast_hardware(machine):
    return dict(gpu_name=machine['name'], os=machine['system'],
                ram_total_gib=machine['ram'] / GiB, vram_total_gib=machine['vram'] / GiB,
                vram_free_gib_start=machine['vram_free'] / GiB)


def _recent(records):
    rows = [r for r in records[:48] if isinstance(r, dict)]
    if rows and all(positive(r.get('recorded_epoch')) for r in rows):
        rows.sort(key=lambda r: r['recorded_epoch'], reverse=True)
    return rows


def _local_in_use(machine, records, version):
    """Use the calibration's ordered, version-preferred window of saved bytes."""
    def values(rows):
        return [r['in_use'] for r in rows if isinstance(r.get('in_use'), dict)
                and all(type(r['in_use'].get(k)) is int for k in ('vram', 'ram'))][:5]
    rows = values([r for r in records if version and r.get('version') == version]) or values(records)
    return {k: max(0, min(machine[k], int(median(r[k] for r in rows))))
            for k in ('vram', 'ram')} if rows else None


def _calibration(machine, hardware, records, params, version, lora=USUAL, one_set=False, fast=None):
    """How much longer than the model says this computer takes, by its own runs with this acceleration LoRA (the usual
    model's unless another is said): the steps of another one cost something else. With `one_set` the runs are all of the set
    that is asked about, which may be the fastest mode, and what they took counts however far it is from the model."""
    lora = (machine.get('usual') or {}).get('lora') if lora is USUAL else lora
    records = [row for row in records if row.get('lora') == lora]
    def ratios(rows):
        found = []
        for row in rows:
            try:
                if row.get('flow', 'full') != 'full' or not positive(row.get('request_seconds')) or row['request_seconds'] > 1e6:
                    continue
                if row.get('fast') != fast:
                    continue  # The prior below is a usual video's: beside it the fastest mode looks like a faster computer.
                shape = row['shape']
                canvas = geometry(**{k: shape[k] for k in ('width', 'height', 'frames')})
                if canvas['frames'] != shape['frames'] or type(row['two_pass']) is not bool:
                    continue
                refs = row.get('reference_rows')
                if row['task'] != 't2va' and not valid_reference_rows(refs):
                    continue  # Legacy material records do not describe their rows.
                request, _, _ = _admit(machine, shape['width'], shape['height'], shape['frames'],
                                       row['base_steps'], row['two_pass'], row['task'],
                                       row['refine_steps'] if row['two_pass'] else 3,
                                       reference_rows=refs, step_cache=row.get('step_cache'),
                                       upscale=row.get('upscale_factor', 2), made_for=row.get('made_for'), lora=lora, fast_mode=fast)
                if request is None:
                    continue
                request['lora_count'] = int(bool(row.get('adapters')))
                flags = dict(TYPICAL_FLAGS, encode_cached=bool(row.get('conditioning_cache_hit')),
                             model_cold=not bool(row.get('model_resident')))
                prior = predict_prior(hardware, request, flags, params)['total']['seconds']
                if positive(prior):
                    found.append(row['request_seconds'] / prior)
                    if len(found) == 5:
                        break
            except (LookupError, TypeError, ValueError, ArithmeticError, AttributeError):
                continue
        return found
    values = ratios([r for r in records if version and r.get('version') == version]) or ratios(records)
    return {'ratio': median(values) if one_set else max(.5, min(2., median(values))), 'runs': len(values)} if values else None


def _whole_records(records, request, adapters):
    # stage_forecast can extrapolate nearby shapes/step counts for live ETA.
    # A heat-map point uses local seconds only for its own complete settings;
    # every other point follows the machine-wide calibration ratio.
    shape = {k: request[k] for k in ('width', 'height', 'frames')}
    rows = dict(video=request.get('reference_video_tokens', 0), audio=request.get('reference_audio_tokens', 0))
    return [r for r in records if r.get('shape') == shape
            and r.get('flow', 'full') == 'full' and r.get('task') == request['task']
            and r.get('adapters', False) == adapters and r.get('two_pass') == request['two_pass']
            and r.get('base_steps') == request['base_steps'] and r.get('refine_steps') == request['refine_steps']
            and r.get('step_cache') == request.get('step_cache') and r.get('lora') == request.get('lora')
            and r.get('upscale_factor', 2) == request.get('upscale_factor', 2)
            and ((request['task'] == 't2va' and r.get('reference_rows') is None)
                 or (valid_reference_rows(r.get('reference_rows')) and r['reference_rows'] == rows))]


def _idle_from_records(machine, records, version):
    """What the machine's recent runs found already in use; the plans start from it."""
    if machine['system'] not in ('Windows', 'Linux') or machine['mac']:
        return False
    idle = _local_in_use(machine, records, version)
    if idle is None:
        return False
    machine.update(idle_in_use=idle, vram_free=machine['vram'] - idle['vram'],
                   ram_available=machine['ram'] - idle['ram'])
    return True


def _without_load(row):
    """A run as if the video model had been in memory; None where it loaded the model and does not say how long that took."""
    load = (row.get('stages') or {}).get('load')
    if type(load) not in (int, float):
        return row if row.get('model_resident') is True else None
    return dict(row, request_seconds=row['request_seconds'] - load, stages=dict(row['stages'], load=0.))


def _own_seconds(request, records, adapters, prior, version):
    """One planned request's time by this machine's own runs of exactly it; None without one."""
    weights = {k: prior['stages'][k]['seconds'] for k in STAGES}
    matches = _whole_records(records, request, adapters)
    return stage_forecast(matches, request, TYPICAL_FLAGS, weights, version=version).get('seconds') if matches else None


def set_seconds(machine, records, *, width, height, frames, steps, two_pass, made_with, step_cache=None, upscale=2, version=None,
                fast_mode=None, made_for=None, lora=None, refine_steps=3, any_first=False):
    """(seconds, sure) of one text-to-video request by this computer's own runs of the same set, and of nothing else; None where
    it cannot be made at once. `records`: local_records with `sets`; `made_with`: as those say it.

    `sure`: a run was exactly this video. Runs of another size or length, or with material, tell how much longer than the model
    says this set takes here; where the set was never run, those of the same pieces with other steps or another first-pass size
    do (not with a cache: how many steps it skips goes by their number). The fastest mode never run has the time it has in the grid,
    by the other videos of the same model here. Without any of these the seconds are None."""
    given, machine = machine, _machine(machine)
    if machine is None:
        return None
    _idle_from_records(machine, _recent(records), version)
    request, _, _ = _admit(machine, width, height, frames, steps, two_pass, refine=refine_steps, step_cache=step_cache,
                           upscale=upscale, fast_mode=fast_mode, made_for=made_for, lora=lora, any_first=any_first)
    if request is None:
        return None
    pieces = [row for row in records if isinstance(row, dict) and row.get('made_with') == made_with and row.get('lora') == lora
              and row.get('fast') == fast_mode and row.get('step_cache') == request.get('step_cache')]
    same = [row for row in pieces if all(row.get(name, usual) == request.get(name, usual) for name, usual in (
        ('two_pass', None), ('base_steps', None), ('refine_steps', None), ('upscale_factor', 2)))]
    if not same and (step_cache or 'none') == 'none':
        same = pieces
    same = _recent(same)                # of this set alone: the newest videos may all be of others
    if not same:
        beside = [row for row in records if isinstance(row, dict) and row.get('made_with') == made_with and row.get('lora') == lora
                  and not row.get('fast')] if fast_mode else []
        return (request_seconds(given, beside, width=width, height=height, frames=frames, steps=steps, two_pass=two_pass, step_cache=step_cache,
                                upscale=upscale, version=version, fast_mode=fast_mode, made_for=made_for, lora=lora, refine_steps=refine_steps,
                                any_first=any_first) if beside else None), False
    request['lora_count'] = 0
    if fast_mode:
        request['fast'] = fast_mode         # as the runs say it
    params, hardware = _params(None), _forecast_hardware(machine)
    prior = predict_prior(hardware, request, TYPICAL_FLAGS, params)
    own = _own_seconds(request, same, False, prior, version)
    if own is not None:
        return own, True
    ratio = _calibration(machine, hardware, same, params, version, lora, one_set=True, fast=fast_mode)
    return prior['total']['seconds'] * ratio['ratio'] if ratio else None, False


def _request_estimate(hardware, request, records, adapters, params, ratio, version):
    """One planned request's time: this machine's own runs of exactly it, else the model times its calibration. Beside it the
    same without what the video model takes to load in it, for with_load; None where those runs do not say."""
    request['lora_count'] = int(adapters)
    prior = predict_prior(hardware, request, TYPICAL_FLAGS, params)
    own = _own_seconds(request, records, adapters, prior, version)
    seconds = prior['total']['seconds'] * ratio if own is None else own
    if own is None:
        return seconds, seconds - prior['stages']['load']['seconds'] * ratio
    return seconds, _own_seconds(request, [row for row in map(_without_load, records) if row], adapters, prior, version)


def with_load(seconds, without, load):
    """The time of a request for which another video model than the one in memory has to be loaded, `load` seconds as that took
    last: they take the place of the load that is in the time already, so none is counted twice. It is never shorter for it."""
    return seconds if load is None or without is None else max(seconds, without + load)


def request_seconds(machine, records, *, width, height, frames, steps, two_pass, adapters=False,
                    step_cache=None, upscale=2, version=None, fast_mode=None, made_for=USUAL, lora=USUAL, refine_steps=3,
                    any_first=False, load=None):
    """The grid's time for one text-to-video request (the figure on Generate's key), or None where it has none. `load`: as
    with_load takes it."""
    machine = _machine(machine)
    if machine is None:
        return None
    records = _recent(records)
    _idle_from_records(machine, records, version)
    request, _, _ = _admit(machine, width, height, frames, steps, two_pass, refine=refine_steps, step_cache=step_cache,
                             upscale=upscale, fast_mode=fast_mode, made_for=made_for, lora=lora, any_first=any_first)
    if request is None:
        return None
    params, hardware = _params(None), _forecast_hardware(machine)
    calibration = _calibration(machine, hardware, records, params, version, request.get('lora'))
    return with_load(*_request_estimate(hardware, request, records, adapters, params,
                                        calibration['ratio'] if calibration else 1., version), load)


def switch_seconds(exact, load):
    """For each size and length of one level (build `without`) the whole seconds it takes longer where its video model has to be
    loaded in place of another one. Beside the times and not in them: a video in parts loads its model once."""
    def longer(said):
        return None if said is None else math.floor(with_load(*said, load) + .5) - math.floor(said[0] + .5)
    return [[longer(said) for said in row] for row in exact]


def build(machine, records, *, aspect='16:9', size=None, task='t2va', adapters=False, version=None,
          in_use=None, longest_wait_seconds=None, references=None, without=None):
    """Return selectable whole seconds and the separate legal-frame boundary.

    Enumerating every legal frame count also finds boundaries between whole
    seconds. A panel-limited row ends at 1450 frames (60 s input).

    `without`, a dict, takes {level: for each size and length what switch_seconds needs}; 'fast' is the fastest mode.
    """
    machine = _machine(machine, in_use)
    if machine is None:
        return dict(UNAVAILABLE)
    records = _recent(records)
    idle_basis = 'local' if in_use is not None and not machine['mac'] else 'default'
    if in_use is None and _idle_from_records(machine, records, version):
        idle_basis = 'local'
    if task not in TASKS or type(adapters) is not bool:
        raise ValueError('Unsupported task or adapters flag.')
    references = normalize_references(task, references)
    if longest_wait_seconds is not None and not positive(longest_wait_seconds):
        raise ValueError('Use a positive longest wait in seconds.')
    sizes = sizes_for(aspect, size)
    lengths = [dict(seconds=s, frames=geometry(seconds=s)['frames']) for s in range(2, 61)]
    length_frames = {l['frames'] for l in lengths}
    params = _params(None)
    hardware = _forecast_hardware(machine)
    calibration = _calibration(machine, hardware, records, params, version)
    ratio = calibration['ratio'] if calibration else 1.
    item = next((v for k, v in params['gpu_speed_table'].items()
                 if gpu_key(k).casefold() == gpu_key(machine['name']).casefold()), {})
    fitted = item.get('training_requests', 0) > 0 and 'G' in item
    # The shipped fit counts requests, not distinct community reports. Do not
    # relabel 77 training requests as 77 reports; unknown support stays null.
    reports = item.get('model_reports')
    basis = 'local' if calibration else 'same_model' if fitted else 'near_model'

    def estimate(request):
        return _request_estimate(hardware, request, records, adapters, params, ratio, version)

    def rows(name, steps, two_pass, step_cache, upscale, fast_mode=None):
        times, exact, codes, slow_by, maxima, frame_maxima, limits = [], [], [], [], [], [], []
        for size_row in sizes:
            admitted = {f: _admit(machine, size_row['width'], size_row['height'], f, steps, two_pass, task,
                                  references=references, step_cache=step_cache, upscale=upscale, fast_mode=fast_mode)
                        for f in range(39, lengths[-1]['frames'] + 1, 17)}
            estimates = {}
            for f, (request, _, _) in admitted.items():
                if request is not None and (longest_wait_seconds is not None
                                            or f in length_frames):
                    estimates[f] = estimate(request)
                    if longest_wait_seconds is not None and estimates[f][0] > longest_wait_seconds:
                        admitted[f] = (None, -1, 'time')
            frames = [f for f, (request, _, _) in admitted.items() if request is not None]
            maximum = max(frames) if frames else None
            frame_maxima.append(maximum)
            maxima.append(max((l['seconds'] for l in lengths if admitted[l['frames']][0] is not None),
                              default=None))
            next_frame = maximum + 17 if maximum is not None else 39
            limits.append('panel' if next_frame > lengths[-1]['frames']
                          else admitted[next_frame][2] if admitted[next_frame][0] is None else None)
            row_times, row_codes, row_slow = [], [], []
            for length in lengths:
                request, code, why = admitted[length['frames']]
                seconds = None
                if request is not None:
                    seconds = max(1, math.floor(estimates[length['frames']][0] + .5))
                row_times.append(seconds)
                row_codes.append(code)
                row_slow.append(why if code > 0 else None)
            times.append(row_times)
            exact.append([None if seconds is None else estimates[length['frames']] for seconds, length in zip(row_times, lengths)])
            codes.append(row_codes)
            slow_by.append(row_slow)
        if without is not None:
            without[name] = exact
        return dict(steps=steps, two_pass=two_pass, step_cache=step_cache, upscale=upscale, estimate_seconds=times,
                    max_seconds=maxima, max_frames=frame_maxima, limit=limits, plan=codes, slow_by=slow_by)

    tiers = {name: rows(name, tier['steps'], tier['two_pass'], tier['step_cache'], tier['upscale'])
             for name, tier in quality_tiers.table(machine['mac']).items()}
    fast = _fast_mode_listing(machine)
    if fast['listed']:
        fast.update(rows('fast', FAST2_STEPS, False, None, 2, fast_mode='fast2'))
        # The page adds these seconds and says "includes first-time setup" until the adapter's folder is built.
        from .fast_tier import SETUP_SECONDS
        fast['setup_owed'] = machine.get('fast_setup_owed') is True
        fast['setup_seconds'] = SETUP_SECONDS if fast['setup_owed'] else 0
        # Where a length does not fit: the light level instead, or the longest length that fits at this size (never
        # shortened without being asked). The page shows the light level only where it fits that size and length.
        fast['shorten_seconds'] = list(fast['max_seconds'])
        fast['actions'] = [['use_light', 'shorten'] if longest is not None else ['use_light'] for longest in fast['max_seconds']]
    default = next((i for i, s in enumerate(sizes) if s['pixels'] == .98), 0)
    result = dict(version=1, status='ready',
                machine=dict(gpu_name=machine['name'], vram_gib=machine['vram'] / GiB,
                             ram_gib=machine['ram'] / GiB, system=machine['system'],
                             compile_owed=machine['compile_owed']),
                aspect=aspect, sizes=sizes, lengths=lengths, tiers=tiers, fast_mode=fast,
                summary=dict(width=sizes[default]['width'], height=sizes[default]['height'], tier='light',
                             max_seconds=tiers['light']['max_seconds'][default],
                             max_frames=tiers['light']['max_frames'][default]),
                diagnostics=dict(basis=basis, model_reports=reports, calibration=calibration,
                                 idle_basis=idle_basis,
                                 idle_in_use_gib={k: round(v / GiB, 3) for k, v in machine['idle_in_use'].items()},
                                 plan_names=dict(PLAN_NAMES)))
    result['revision'] = content_revision(result)
    return result

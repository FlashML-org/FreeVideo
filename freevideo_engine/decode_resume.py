"""Validate retained sampling results before a decoder-only retry; Torch-free IO."""
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import tempfile

from . import shared_file

# These change where immutable weights live, not the requested sampling math.
ENGINE_PLACEMENT = frozenset(('resident_blocks', 'pin_host_gb', 'pin_host_weights',
    'preload_host', 'stream_weights', 'prefetch', 'offload_refiner', 'adaln_disk_cache'))
DECODER_PLACEMENT = frozenset(('offload', 'prefetch', 'preload', 'pin_weights',
    'stream_output', 'stream_weights', 'resident_blocks'))
# Compute partitions change floating-point reduction order, not what a pass
# computes. An OOM retry shrinks them for the second pass, so a retained first
# pass stays valid across them.
COMPUTE_PARTITION = frozenset(('head_chunk', 'window_batch', 'ff_chunk', 'projection_chunk', 'head_parallelism',
    'attention_cpu_outputs', 'grouped_attention_outputs', 'fp8_ff_recompute', 'residual_offload', 'query_chunk'))
SAMPLE_FIELDS = ('config', 'sample_seconds', 'step_seconds', 'finite_latents', 'geometry',
    'conditioning_info', 'conditioning_shape', 'offload', 'residual_offload_steps', 'locked_copy_refusals',
    'attention_backend_calls', 'head_execution', 'text_refinement', 'sampling_memory',
    'load_seconds', 'load_breakdown', 'load_peak_allocated_bytes', 'load_peak_reserved_bytes',
    'torch_peak_allocated_bytes', 'torch_peak_reserved_bytes', 'latent_save_seconds', 'sample_metrics_scope',
    'sampling_plan', 'sampling_passes', 'latent_upscale', 'refinement', 'fp8_kernel_calls', 'continuation', 'audio_context')


def _sound_starts(metrics):
    """The first frame of each sampling pass: one, except where a long video's sound was redone in several."""
    redo = metrics.get('redo_audio')
    if not isinstance(redo, dict) or 'passes' not in redo:
        return [0]
    from .redo_audio import pass_starts
    starts = pass_starts(redo['frames'])
    if len(starts) != redo['passes']:
        raise ValueError('The recorded sound passes do not fit the video length')
    return starts


def completed_sampling(metrics):
    """A retained completion receipt, including interrupted sampler cleanup."""
    if not isinstance(metrics, dict) or metrics.get('success') is not False:
        return False
    phase = metrics.get('phase')
    if phase not in ('decode', 'sample_finalize'):
        return False
    if phase == 'sample_finalize' and metrics.get('sampling_checkpoint_complete') is not True:
        return False
    config, steps = metrics.get('config'), metrics.get('step_seconds')
    if isinstance(config, dict) and config.get('fast_tier'):
        # The fastest mode draws its pixels from its last step's features, which are not kept: the saved latents alone
        # would go through another decoder. Its last step is made again instead, from the saved one before it.
        return False
    from .two_pass import steps as expected_steps
    try:
        total = expected_steps(metrics.get('sampling_plan')) * len(_sound_starts(metrics))
    except (ValueError, AttributeError, TypeError, KeyError):
        return False
    return (metrics.get('finite_latents') is True and isinstance(config, dict)
            and type(config.get('steps')) is int
            and config['steps'] == (metrics.get('sampling_plan') or {}).get('base_steps', 8)
            and isinstance(steps, list) and len(steps) == total
            and all(type(value) in (int, float) and math.isfinite(value) and value > 0 for value in steps)
            and isinstance(metrics.get('sampling_provenance'), dict) and bool(metrics['sampling_provenance']))


def save_sampling(value, artifacts, torch):
    """Expose a complete archive atomically; a failed save cannot replace it."""
    artifacts = Path(artifacts)
    artifacts.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix='latents.', suffix='.tmp', dir=artifacts, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        torch.save(value, temporary)
        shared_file.replace(temporary, artifacts / 'latents.pt')
    finally:
        temporary.unlink(missing_ok=True)


def _digest(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _upscaler_digest(path):
    """The upscaler's content digest, from the verified-models ledger when it covers this copy.

    Each two-pass request names the upscaler in two retained identities (the
    second pass's input and the final latents). Hashing the whole checkpoint
    for each kept the GPU idle between the passes and before decoding. The
    ledger knows a copy only while its size and times are unchanged since its
    content was hashed; any other copy, or an unreadable ledger, is hashed here.
    """
    from .two_pass import UPSCALER, verified_checkpoint
    path = Path(path)
    try:
        if verified_checkpoint(path):
            return UPSCALER['sha256']
    except (OSError, ValueError):
        pass
    return _digest(path)


def _plan_without_staged(plan):
    return {k: v for k, v in plan.items() if k != 'staged'} if isinstance(plan, dict) else plan


def _canvas_without_staged(canvas):
    if isinstance(canvas, dict) and isinstance(canvas.get('sampling_plan'), dict):
        return dict(canvas, sampling_plan=_plan_without_staged(canvas['sampling_plan']))
    return canvas


def _without_staged(value):
    """A copy of `value` whose sampling plan lacks `staged` in its two stored places.

    The controller keeps the plan twice: as `sampling_plan` and inside the
    canvas (`geometry`), and the canvas is also part of the saved identity.
    Nothing else is normalised.
    """
    if not isinstance(value, dict):
        return value
    result = dict(value)
    if 'sampling_plan' in result:
        result['sampling_plan'] = _plan_without_staged(result['sampling_plan'])
    if 'geometry' in result:
        result['geometry'] = _canvas_without_staged(result['geometry'])
    return result


def same_identity(left, right):
    """Equal sampling identities, ignoring the plan's `staged` marker.

    A plan made before the marker existed (a 20-step preview of a large canvas
    kept in the previous version) differs from today's plan of the same request
    only by that key; every field that decides the math is still compared.
    """
    return _portable(_without_staged(left)) == _portable(_without_staged(right))


def first_difference(left, right):
    """The name of the first field by which same_identity would tell these two apart, or None."""
    left, right = _portable(_without_staged(left)), _portable(_without_staged(right))
    return next((name for name in {**right, **left} if left.get(name) != right.get(name)), None)


def _portable(value):
    """The conditioning, a continuation's first-frame picture and its sound are named by their content: the same file in
    another folder is the same (the film's opening sound is written beside each result). Only the comparison leaves the
    paths out, so identities saved with them still match."""
    if not isinstance(value, dict):
        return value
    if value.get('conditioning_sha256'):
        value = {key: item for key, item in value.items() if key != 'conditioning'}
    continuation = value.get('continuation')
    if isinstance(continuation, dict):
        named = {field: {key: item for key, item in continuation[field].items() if key != 'path'}
                 for field in ('anchor', 'sound')
                 if isinstance(continuation.get(field), dict) and continuation[field].get('sha256')}
        if named:
            value = dict(value, continuation=dict(continuation, **named))
    return value


def same_canvas(saved, canvas):
    """The saved canvas equals the request's, ignoring the plan's `staged` marker."""
    return _canvas_without_staged(saved) == _canvas_without_staged(canvas)


def sampling_provenance(request):
    """Bind the result to the exact conditioning, model manifest and math."""
    from .model_folder import manifest_digest
    from .paths import base_path
    options = request['engine_options']
    if (type(request.get('seed')) is not int or not isinstance(request.get('geometry'), dict)
            or not isinstance(options, dict) or not isinstance(request.get('decoder_options'), dict)):
        raise ValueError('Invalid sampling request identity')
    result = dict(version=1, seed=request['seed'], geometry=request['geometry'],
        cache=str(Path(request['cache']).resolve()),
        cache_manifest_sha256=manifest_digest(request['cache']),
        conditioning=str(Path(request['conditioning']).resolve()),
        conditioning_sha256=_digest(request['conditioning']),
        base=str(Path(options.get('base') or base_path()).resolve()),
        engine_math={key: value for key, value in options.items() if key not in ENGINE_PLACEMENT},
        decoder_math={key: value for key, value in request['decoder_options'].items() if key not in DECODER_PLACEMENT})
    if 'sampling_plan' in request:
        from .two_pass import steps
        steps(request['sampling_plan'])
        result.update(version=2, sampling_plan=request['sampling_plan'])
        if request['sampling_plan'].get('upscaler_sha256'):
            result['upscaler_sha256'] = _upscaler_digest(request['upscaler_checkpoint'])
            if result['upscaler_sha256'] != request['sampling_plan']['upscaler_sha256']:
                raise ValueError('Latent upscaler differs from the planned checkpoint')
    if request.get('hide_tail_frames'):
        result['hide_tail_frames'] = request['hide_tail_frames']
    if request.get('continuation') is not None:
        # A retry's identity binds the accepted bytes, without embedding the
        # snapshot again or making a relocation change computation identity.
        value = request['continuation']
        tail = value.get('tail')
        if isinstance(tail, dict) and Path(tail.get('snapshot') or '.').is_file():
            # The request as it was sent asks for the ending to be encoded; the worker goes on with the
            # record it wrote. A retry compares the two, so both are named by that record.
            value = dict({key: item for key, item in value.items() if key != 'tail'},
                         snapshot_sha256=_digest(tail['snapshot']), source_id=tail['source_id'])
        result['continuation'] = {key: item for key, item in value.items()
                                  if key not in ('snapshot', 'snapshot_data', 'source_video')}
    if request.get('original_audio') is not None:
        from .original_audio import verify, identity
        verify(request['original_audio'])
        result['original_audio'] = identity(request['original_audio'])
    return result


def load_saved_sampling(request, torch, *, continuation_tail_callback=None):
    """Load verified CPU tensors; caller controls CUDA admission and transfer."""
    resume = request['resume_decode']
    if not isinstance(resume, dict) or any(not isinstance(resume.get(key), str) or not resume[key]
                                           for key in ('latents', 'metrics', 'request')):
        raise ValueError('Invalid decoder retry source')
    paths = {key: Path(resume[key]).resolve() for key in ('latents', 'metrics', 'request')}
    if len({path.parent for path in paths.values()}) != 1 or len(set(paths.values())) != 3:
        raise ValueError('Decoder retry artifacts must belong to one retained attempt')
    prior = json.loads(paths['request'].read_text(encoding='utf-8'))
    previous = json.loads(paths['metrics'].read_text(encoding='utf-8'))
    if not isinstance(prior, dict) or not isinstance(previous, dict):
        raise ValueError('Invalid retained sampling records')
    if not completed_sampling(previous):
        raise ValueError('Decoder retry requires all planned finite sampling steps')
    provenance = sampling_provenance(request)
    if (not same_identity(provenance, sampling_provenance(prior))
            or not same_identity(provenance, previous.get('sampling_provenance'))):
        raise ValueError('Retained sampling does not match this request and its current inputs')
    canvas = request['geometry']
    if any(previous.get('geometry', {}).get(key) != canvas[key] for key in ('width', 'height', 'frames', 'fps')):
        raise ValueError('Retained sampling geometry differs from the request')
    value = torch.load(str(paths['latents']), map_location='cpu', weights_only=True)
    if (not isinstance(value, dict) or type(value.get('seed')) is not int or value['seed'] != request['seed']
            or not same_canvas(value.get('geometry'), canvas) or not same_identity(value.get('sampling_provenance'), provenance)):
        raise ValueError('Retained latent provenance differs from the sampling receipt')
    width, height, frames, fps = (canvas[key] for key in ('width', 'height', 'frames', 'fps'))
    if (any(type(n) is not int or n <= 0 for n in (width, height, frames, fps))
            or width % 32 or height % 32 or frames % 17 != 5 or fps != 24):
        raise ValueError('Invalid retained H3 sampling geometry')
    starts = _sound_starts(previous)
    if len(starts) > 1:
        from .redo_audio import pass_frames
        if pass_frames(previous['redo_audio']['frames']) != frames:
            raise ValueError('Retained sampling geometry differs from the request')
    # Pinned H3 contract: video C=24, spatial stride=16; stereo audio C=32
    # with 40 latent frames/s. These are also the official sampler's layouts.
    shapes = {'video': (1, 24, (frames - 5) // 17 * 5 + 2, height // 16, width // 16),
              # Sound redone in passes is retained whole: up to the end of the last one.
              'audio': (2, 32, round(starts[-1] / fps * 40) + round(frames / fps * 40))}
    for key, shape in shapes.items():
        tensor = value.get(key)
        if (not isinstance(tensor, torch.Tensor) or tensor.device.type != 'cpu'
                or tuple(tensor.shape) != shape or not tensor.is_floating_point()
                or not bool(torch.isfinite(tensor).all())):
            raise ValueError('Retained %s latents are malformed or non-finite' % key)
    source = previous.get('sampling_source_metrics')
    if not isinstance(source, dict):
        source = {key: previous[key] for key in SAMPLE_FIELDS if key in previous}
    metrics = {key: copy.deepcopy(previous[key]) for key in SAMPLE_FIELDS if key in previous
               and not key.startswith(('load_', 'torch_peak_')) and key != 'latent_save_seconds'}
    metrics.update(sampling_reused=True, sampling_source_attempt=previous.get('sampling_source_attempt',
        prior.get('resource_attempt')), sampling_provenance=provenance,
        sampling_source_metrics=copy.deepcopy(source), load_seconds=0.,
        sampling_metrics_scope='Reused completed sampling; sampling times and peaks belong to the source attempt.',
        work_seconds_scope='Current decoder retry, including retained latent validation and transfer only.')
    if continuation_tail_callback is not None:
        continuation_tail_callback(value.get('continuation_tail'))
    return value['video'], value['audio'], metrics, Path(provenance['base'])


def retain_latents(source, artifacts):
    """Keep the source attempt intact and satisfy final artifact validation."""
    source, artifacts = Path(source), Path(artifacts)
    artifacts.mkdir(parents=True, exist_ok=True)
    destination = artifacts / 'latents.pt'
    try:
        os.link(source, destination)
    except FileExistsError:
        if not os.path.samefile(source, destination):
            raise
    except OSError:
        with source.open('rb') as incoming, destination.open('xb') as outgoing:
            shutil.copyfileobj(incoming, outgoing, length=1024 * 1024)


def refine_provenance(request):
    """Identity of a completed first pass: the sampling identity without compute partitions or decoding."""
    result = sampling_provenance(request)
    if result.get('version') != 2:
        raise ValueError('A retained first pass requires a two-pass sampling plan')
    result['engine_math'] = {key: value for key, value in result['engine_math'].items() if key not in COMPUTE_PARTITION}
    result.pop('decoder_math', None)
    return dict(result, scope='first-pass')


def step_identity(request, first_options=None):
    """What the saved steps of a first pass belong to: the sampling identity without decoding, and those compute options
    of this pass that differ from the engine's. A retry gives the pass no options of its own (first_pass_policy): the
    ones that only repeat the engine's must not tell the two apart.

    As for a retained first pass, how the work is grouped is no part of it (COMPUTE_PARTITION): after a lost card or a
    full one the next attempt groups less at a time, and starting over would throw every finished step away. A pass
    continued in other groups rounds differently from there on, so its bytes are neither attempt's; step_grouping()
    goes with the saved step and says when that happened."""
    result = sampling_provenance(request)
    result.pop('decoder_math', None)
    result.pop('conditioning', None)   # where it lies; its content is in conditioning_sha256
    return _step_parts(dict(result, scope='first-pass-steps'), result['engine_math'], first_options or {})


def _step_parts(result, engine, first):
    engine = _ungrouped(engine)
    return dict(result, engine_math=engine, first_pass_compute={
        key: value for key, value in _ungrouped(first).items() if key not in engine or engine[key] != value})


def _ungrouped(options):
    return {key: value for key, value in options.items() if key not in COMPUTE_PARTITION and key not in ENGINE_PLACEMENT}


def split_identity(saved):
    """(the step identity, the grouping) of a saved step whose identity still holds how the work was grouped, as FreeVideo
    up to 0.7.9 wrote it: the pass it belongs to goes on after an update."""
    parts = [saved.get(key) if isinstance(saved, dict) else None for key in ('engine_math', 'first_pass_compute')]
    if not all(isinstance(part, dict) for part in parts):
        return saved, None
    grouping = {key: value for part in parts for key, value in part.items() if key in COMPUTE_PARTITION}
    return _step_parts(saved, *parts), grouping


def step_grouping(request, first_options=None):
    """How this pass groups its work: the engine's options with the pass's own on top."""
    options = {**request['engine_options'], **(first_options or {})}
    return {key: options[key] for key in sorted(COMPUTE_PARTITION) if key in options}


def save_refine_input(value, artifacts, torch):
    """Retain the upscaled, cropped first pass atomically before the second pass."""
    artifacts = Path(artifacts)
    artifacts.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix='refine-input.', suffix='.tmp', dir=artifacts, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        torch.save(value, temporary)
        temporary.replace(artifacts / 'refine-input.pt')
    finally:
        temporary.unlink(missing_ok=True)


def keep_refine_input(source, artifacts):
    """A reused first pass as this attempt's own retained input: a link where the disk allows one."""
    artifacts = Path(artifacts)
    artifacts.mkdir(parents=True, exist_ok=True)
    target = artifacts / 'refine-input.pt'
    target.unlink(missing_ok=True)
    try:
        os.link(source, target)
    except OSError:
        temporary = artifacts / 'refine-input.copy.tmp'
        try:
            shutil.copyfile(source, temporary)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)


def save_first_pass(value, artifacts, torch):
    """Retain a preview's first pass atomically: the input of a later upscale."""
    artifacts = Path(artifacts)
    artifacts.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix='first-pass.', suffix='.tmp', dir=artifacts, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        torch.save(value, temporary)
        temporary.replace(artifacts / 'first-pass.pt')
    finally:
        temporary.unlink(missing_ok=True)


def first_pass_complete(metrics):
    """A finished preview retained its whole first pass, before the latent upscale."""
    if (not isinstance(metrics, dict) or metrics.get('success') is not True or metrics.get('preview') is not True
            or metrics.get('first_pass_checkpoint_complete') is not True
            or not isinstance(metrics.get('refine_provenance'), dict)):
        return False
    plan, passes = metrics.get('sampling_plan'), metrics.get('sampling_passes')
    if not isinstance(plan, dict) or not plan.get('enabled') or not isinstance(passes, list) or len(passes) != 1:
        return False
    first = passes[0]
    if not isinstance(first, dict):
        return False
    steps, seconds = first.get('step_seconds'), first.get('sample_seconds')
    return (isinstance(steps, list) and len(steps) == plan.get('base_steps')
            and all(type(value) in (int, float) and math.isfinite(value) and value > 0 for value in steps)
            and type(seconds) in (int, float) and math.isfinite(seconds) and seconds >= 0)


def load_first_pass(request, torch):
    """Load a finished preview's first pass on the CPU; the caller moves it to the GPU."""
    resume = request['resume_first_pass']
    if not isinstance(resume, dict) or any(not isinstance(resume.get(key), str) or not resume[key]
                                           for key in ('input', 'metrics', 'request')):
        raise ValueError('Invalid preview source')
    paths = {key: Path(resume[key]).resolve() for key in ('input', 'metrics', 'request')}
    if len({path.parent for path in paths.values()}) != 1 or len(set(paths.values())) != 3:
        raise ValueError('Preview artifacts must belong to one finished preview')
    prior = json.loads(paths['request'].read_text(encoding='utf-8'))
    previous = json.loads(paths['metrics'].read_text(encoding='utf-8'))
    if not isinstance(prior, dict) or not first_pass_complete(previous):
        raise ValueError('Upscaling requires a finished preview')
    # The files it was made from are beside it, also after the folder of creations was moved.
    from .moved_works import here
    prior = here(prior, prior.get('output'), paths['request'].parent.with_suffix('.mp4'))
    provenance = refine_provenance(request)
    if (not same_identity(provenance, refine_provenance(prior))
            or not same_identity(provenance, previous['refine_provenance'])):
        raise ValueError('The preview does not match this request and its current inputs')
    canvas, first = request['geometry'], request['sampling_plan']['first']
    value = torch.load(str(paths['input']), map_location='cpu', weights_only=True)
    if (not isinstance(value, dict) or type(value.get('seed')) is not int or value['seed'] != request['seed']
            or not same_canvas(value.get('geometry'), canvas) or not same_identity(value.get('refine_provenance'), provenance)):
        raise ValueError('Preview first-pass provenance differs from its receipt')
    width, height, frames, fps = first['width'], first['height'], first['frames'], canvas['fps']
    if (any(type(n) is not int or n <= 0 for n in (width, height, frames, fps))
            or width % 32 or height % 32 or frames % 17 != 5 or fps != 24 or frames != canvas['frames']):
        raise ValueError('Invalid preview first-pass geometry')
    # The first pass samples the smaller planned canvas: video C=24 with
    # stride 16; stereo audio C=32 at 40/s for the same duration.
    shapes = {'video': (1, 24, (frames - 5) // 17 * 5 + 2, height // 16, width // 16),
              'audio': (2, 32, round(frames / fps * 40))}
    for key, shape in shapes.items():
        tensor = value.get(key)
        if (not isinstance(tensor, torch.Tensor) or tensor.device.type != 'cpu'
                or tuple(tensor.shape) != shape or not tensor.is_floating_point()
                or not bool(torch.isfinite(tensor).all())):
            raise ValueError('Preview first-pass %s latents are malformed or non-finite' % key)
    receipt = dict(first_pass_reused=True, first_pass_source='preview', refine_provenance=provenance,
                   first_pass_source_output=prior.get('output'),
                   first_pass_scope='Reused the first pass of a finished preview; its times and peaks '
                                    'belong to that preview.')
    return value['video'], value['audio'], copy.deepcopy(previous['sampling_passes'][0]), receipt


def refine_checkpoint_complete(metrics):
    """A failed attempt retained its full first pass, latent upscale and crop."""
    if (not isinstance(metrics, dict) or metrics.get('success') is not False
            or metrics.get('refine_checkpoint_complete') is not True
            or not isinstance(metrics.get('refine_provenance'), dict)):
        return False
    plan, passes = metrics.get('sampling_plan'), metrics.get('sampling_passes')
    if not isinstance(plan, dict) or not plan.get('enabled') or not isinstance(passes, list) or not passes:
        return False
    first, lifted = passes[0], metrics.get('latent_upscale')
    if not isinstance(first, dict) or not isinstance(lifted, dict):
        return False
    steps = first.get('step_seconds')
    seconds = [first.get('sample_seconds'), lifted.get('stage_seconds')]
    return (isinstance(steps, list) and len(steps) == plan.get('base_steps')
            and all(type(value) in (int, float) and math.isfinite(value) and value > 0 for value in steps)
            and all(type(value) in (int, float) and math.isfinite(value) and value >= 0 for value in seconds))


def load_refine_input(request, torch, *, continuation_tail_callback=None):
    """Load a verified retained first pass on the CPU; the caller moves it to the GPU."""
    resume = request['resume_refine']
    if not isinstance(resume, dict) or any(not isinstance(resume.get(key), str) or not resume[key]
                                           for key in ('input', 'metrics', 'request')):
        raise ValueError('Invalid first-pass retry source')
    paths = {key: Path(resume[key]).resolve() for key in ('input', 'metrics', 'request')}
    if len({path.parent for path in paths.values()}) != 1 or len(set(paths.values())) != 3:
        raise ValueError('First-pass retry artifacts must belong to one retained attempt')
    prior = json.loads(paths['request'].read_text(encoding='utf-8'))
    previous = json.loads(paths['metrics'].read_text(encoding='utf-8'))
    if not isinstance(prior, dict) or not refine_checkpoint_complete(previous):
        raise ValueError('First-pass retry requires a complete retained first pass')
    provenance = refine_provenance(request)
    if (not same_identity(provenance, refine_provenance(prior))
            or not same_identity(provenance, previous['refine_provenance'])):
        raise ValueError('Retained first pass does not match this request and its current inputs')
    canvas = request['geometry']
    value = torch.load(str(paths['input']), map_location='cpu', weights_only=True)
    if (not isinstance(value, dict) or type(value.get('seed')) is not int or value['seed'] != request['seed']
            or not same_canvas(value.get('geometry'), canvas) or not same_identity(value.get('refine_provenance'), provenance)):
        raise ValueError('Retained first-pass provenance differs from its receipt')
    width, height, frames, fps = (canvas[key] for key in ('width', 'height', 'frames', 'fps'))
    if (any(type(n) is not int or n <= 0 for n in (width, height, frames, fps))
            or width % 32 or height % 32 or frames % 17 != 5 or fps != 24):
        raise ValueError('Invalid retained H3 first-pass geometry')
    # The second pass refines at the requested canvas: same layouts as the
    # final latents (video C=24, stride 16; stereo audio C=32 at 40/s).
    shapes = {'video': (1, 24, (frames - 5) // 17 * 5 + 2, height // 16, width // 16),
              'audio': (2, 32, round(frames / fps * 40))}
    for key, shape in shapes.items():
        tensor = value.get(key)
        if (not isinstance(tensor, torch.Tensor) or tensor.device.type != 'cpu'
                or tuple(tensor.shape) != shape or not tensor.is_floating_point()
                or not bool(torch.isfinite(tensor).all())):
            raise ValueError('Retained first-pass %s latents are malformed or non-finite' % key)
    first = copy.deepcopy(previous['sampling_passes'][0])
    lifted = copy.deepcopy(previous['latent_upscale'])
    receipt = dict(first_pass_reused=True, refine_provenance=provenance,
                   first_pass_source_attempt=previous.get('refine_source_attempt', prior.get('resource_attempt')),
                   first_pass_scope='Reused the retained first pass, latent upscale and crop; their times and '
                                    'peaks belong to the source attempt.')
    if continuation_tail_callback is not None:
        continuation_tail_callback(value.get('continuation_first'))
    return value['video'], value['audio'], first, lifted, receipt


def save_refine_progress(value, artifacts, torch):
    """Retain the second pass's state after a completed step, atomically."""
    artifacts = Path(artifacts)
    artifacts.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix='refine-progress.', suffix='.tmp', dir=artifacts, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        torch.save(value, temporary)
        temporary.replace(artifacts / 'refine-progress.pt')
    finally:
        temporary.unlink(missing_ok=True)


def load_refine_progress(request, torch, resume, rows_shape):
    """Verified (step, rows, step_seconds) of an interrupted second pass, else None.

    Resuming is an optimization over repeating the pass: any doubt returns None
    and the caller samples every refinement step again. The file must sit next
    to the retained first pass this request already validated, carry the same
    first-pass identity, restart seed and canvas, and hold finite rows of the
    shape the next step expects.
    """
    try:
        source = resume.get('progress') if isinstance(resume, dict) else None
        if not isinstance(source, str) or not source:
            return None
        path = Path(source).resolve()
        if path.name != 'refine-progress.pt' or not path.is_file() or path.stat().st_size <= 0:
            return None
        if path.parent.parent != Path(resume['input']).resolve().parent.parent:
            return None  # a retained attempt of this request
        plan = request['sampling_plan']
        steps = plan['refine_steps']
        provenance = refine_provenance(request)
        value = torch.load(str(path), map_location='cpu', weights_only=True)
        restart = (request['seed'] + plan['restart_seed_offset']) % (1 << 64)
        if (not isinstance(value, dict) or type(value.get('seed')) is not int or value['seed'] != restart
                or not same_canvas(value.get('geometry'), request['geometry'])
                or not same_identity(value.get('refine_provenance'), provenance)):
            return None
        done, seconds, rows = value.get('step'), value.get('step_seconds'), value.get('video')
        if type(done) is not int or not 0 < done < steps:
            return None
        if (not isinstance(seconds, list) or len(seconds) != done
                or any(type(item) not in (int, float) or not math.isfinite(item) or item <= 0 for item in seconds)):
            return None
        if (not isinstance(rows, torch.Tensor) or rows.device.type != 'cpu' or rows.dtype != torch.float32
                or tuple(rows.shape) != tuple(rows_shape) or not bool(torch.isfinite(rows).all())):
            return None
        return done, rows, [float(item) for item in seconds]
    except Exception:  # corrupt pickles raise many types; an unusable file only costs the shortcut
        return None

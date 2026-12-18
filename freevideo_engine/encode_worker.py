"""Run the native H3 encoder library in the isolated compute environment.

Standalone encoding exits before video; an interactive worker may retain a
compatible encoder while live resources permit. Qwen weights and conditioning are
shared with the pinned ComfyUI model library, without deploying its application.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import time
from .monitoring import save
from .processes import worker_signals
from .encoder_checkpoint import resolve_encoder


def encoder_on_gpu(clip):
    patcher = clip.patcher
    return (getattr(patcher.current_loaded_device(), 'type', None) == 'cuda' and
            patcher.loaded_size() >= patcher.model_size() > 0)


def cancel_check(cancel):
    """Raise PreloadCancelled once the cancel file exists: speculative work yields to foreground work."""
    from .idle_encoder import PreloadCancelled
    cancel = Path(cancel)

    def check():
        if cancel.exists():
            raise PreloadCancelled('New foreground work takes priority')
    return check


# How often the encoder's placement takes the live RAM reading between module transfers (see preload).
RAM_CHECK_SECONDS = .5


def preload(clip, request, resident):
    """Only weight placement; independent of the next prompt or input media."""
    import torch
    import comfy.model_management as memory
    from .idle_encoder import PreloadCancelled, interruptible_load
    from .resident_models import gpu_bytes, GiB
    started = time.perf_counter()
    cancel = Path(request['cancel'])
    before = gpu_bytes(clip)
    result = dict(success=True, state='loading', gpu_bytes_before=before,
                  scope='GPU weights only; no prompt encoding or inference',
                  gpu_budget_bytes=resident.gpu_budget,
                  resource_decision=request.get('idle_resource_decision'))
    updated, fitted = [started], [None]
    def check():
        if cancel.exists():
            raise PreloadCancelled('New foreground work takes priority')
        if resident.available() < 256*1024**2:
            raise MemoryError('Live memory pressure; stop speculative placement')
        # The live RAM reading walks this process's whole mapping (ram_fits): it runs before each module moves to the
        # card, thousands of times per model, so it is taken at most every RAM_CHECK_SECONDS. Meanwhile the watching
        # process reads available memory ten times a second and cancels this placement under pressure (cancel above).
        now = time.perf_counter()
        if fitted[0] is None or now - fitted[0] >= RAM_CHECK_SECONDS:
            fitted[0] = now
            if not resident.ram_fits(256*1024**2):
                raise MemoryError('Live memory pressure; stop speculative placement')
        now = time.perf_counter()
        if now - updated[0] >= .5:
            result.update(gpu_bytes_after=gpu_bytes(clip), elapsed_seconds=now-started)
            save(request['metrics'], result)
            updated[0] = now
    try:
        if encoder_on_gpu(clip):
            result.update(state='ready', reason='Encoder already fully resident')
        elif resident.available() < 2*GiB:
            result.update(state='skipped', reason='Keep useful resident models; insufficient spare GPU workspace')
        else:
            check()
            save(request['metrics'], result)
            _, total = torch.cuda.mem_get_info()
            # The native planner already honors the live budget; the allocator
            # additionally bounds an unexpected speculative allocation.
            torch.cuda.set_per_process_memory_fraction(min(1., resident.gpu_budget/total))
            try:
                with interruptible_load(clip.patcher, check):
                    memory.load_models_gpu([clip.patcher], memory_required=0)
                    torch.cuda.synchronize()
            finally:
                torch.cuda.set_per_process_memory_fraction(1.)
            result.update(state='ready' if encoder_on_gpu(clip) else 'partial',
                          reason='Prepared weights in spare VRAM without encoding a prompt')
    except (PreloadCancelled, MemoryError, torch.OutOfMemoryError) as error:
        resident.drop('encoder', 'Speculative preload interrupted; foreground work wins')
        result.update(state='cancelled' if isinstance(error, PreloadCancelled) else 'released', reason=str(error))
    except Exception:
        # An unfinished placement left its weights where they were; never keep it.
        resident.drop('encoder', 'Speculative preload failed; partial placement discarded')
        raise
    result.update(gpu_bytes_after=gpu_bytes(clip), elapsed_seconds=time.perf_counter()-started,
                  torch_peak_allocated_bytes=torch.cuda.max_memory_allocated(),
                  torch_peak_reserved_bytes=torch.cuda.max_memory_reserved())
    save(request['metrics'], result)
    print(json.dumps(dict(event='encoder_prewarm_complete', **result)), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request', type=Path)
    parser.add_argument('--comfy-root', type=Path)
    parser.add_argument('--check-library', action='store_true', help='Import the native encoder without UI or model weights')
    args = parser.parse_args()
    if not args.check_library and not args.request:
        parser.error('--request is required for encoding')
    if args.check_library:
        # The setup check is the first import of torch on this computer: a missing Visual C++ runtime says so here.
        # (In a child process: this one imports torch next and must find the libraries exactly where torch would.)
        from .vc_runtime import require_in_child
        require_in_child()
    request = json.loads(args.request.read_text(encoding='utf-8')) if args.request else {}
    started = time.perf_counter()
    if request.get('metrics'):
        save(request['metrics'], {'success': False, 'phase': 'encoder_import'})
    try:
        with worker_signals():
            encode(args, request)
    except BaseException as error:
        from .app_control import annotate
        annotate(error)
        if request.get('metrics'):
            record = json.loads(Path(request['metrics']).read_text(encoding='utf-8'))
            record.update(success=False, error=repr(error), work_seconds=time.perf_counter() - started)
            from .adaptive import classify_failure
            record['failure'] = classify_failure(error)
            from .runtime_libraries import mismatch, diagnose
            if mismatch(error):
                record['failure']['runtime_libraries'] = diagnose()
            save(request['metrics'], record)
            if 'torch' in sys.modules and sys.modules['torch'].cuda.is_initialized():
                from .encoder_memory import failure_resources
                record['failure'].update(failure_resources(sys.modules['torch'],
                    query_cuda=record['failure']['kind'] != 'cuda_error'))
                record['gpu'] = record['failure']['gpu']
                for target, source in (('torch_peak_allocated_bytes', 'peak_allocated_bytes'),
                                       ('torch_peak_reserved_bytes', 'peak_reserved_bytes')):
                    if source in record['gpu']:
                        record[target] = record['gpu'][source]
            save(request['metrics'], record)
        raise


def start_read_ahead(trace, path, request):
    """Read the checkpoint into the OS cache while the model is copied to the device.

    Speculative: any failure here leaves the loader exactly as before. Once per
    request: a later attempt's copy does not start it again."""
    if getattr(trace, 'read_ahead', None) is not None or 'encoder_read_ahead' in trace.data:
        return
    try:
        from .encoder_read_ahead import EncoderReadAhead
        from .encoder_progress import checkpoint_read_reporter
        trace.read_ahead = EncoderReadAhead(path, ram_budget_bytes=request.get('ram_budget_bytes'),
                                            progress=checkpoint_read_reporter()).start()
    except Exception as error:
        trace.data['encoder_read_ahead'] = dict(state='failed', reason=type(error).__name__ + ': ' + str(error))


def stop_read_ahead(trace):
    """Stop the checkpoint read-ahead, once, and keep what it read in the metrics."""
    reader = getattr(trace, 'read_ahead', None)
    if reader is not None and 'encoder_read_ahead' not in trace.data:
        trace.data['encoder_read_ahead'] = reader.close()


def start_layer_window(trace, clip, path):
    """Read the streamed layers ahead of the forward pass when the whole-file read-ahead could not.

    Speculative like the readers above: any failure leaves the encode exactly as before. Once per request."""
    if getattr(trace, 'layer_window', None) is not None or 'encoder_window' in trace.data:
        return
    if os.environ.get('FREEVIDEO_ENCODER_WINDOW', 'auto').lower() in ('off', '0', 'false'):
        trace.data['encoder_window'] = dict(state='skipped', reason='Disabled by FREEVIDEO_ENCODER_WINDOW')
        return
    if (trace.data.get('encoder_read_ahead') or {}).get('state') == 'ready':
        trace.data['encoder_window'] = dict(state='skipped', reason='The whole checkpoint is already in the OS cache')
        return
    try:
        from .encoder_checkpoint import owns_readonly_tensor
        from .encoder_window import LayerWindow, layer_modules
        modules = layer_modules(clip.cond_stage_model, owns_readonly_tensor)
        release = os.environ.get('FREEVIDEO_ENCODER_WINDOW_RELEASE', 'auto').lower() not in ('off', '0', 'false')
        trace.layer_window = window = LayerWindow(path, modules, release=release)
        window.start()
    except Exception as error:
        trace.data['encoder_window'] = dict(state='failed', reason=type(error).__name__ + ': ' + str(error))


def stop_layer_window(trace):
    """Stop the layer window, once, and keep what it did in the metrics."""
    window = getattr(trace, 'layer_window', None)
    if window is None:
        return
    if 'encoder_window' not in trace.data:
        trace.data['encoder_window'] = window.close()
    # The window's table of layers would keep every encoder layer (and its weights on the card) alive
    # for as long as the request's trace lives, after the encoder itself has left.
    window.modules = {}
    trace.layer_window = None


def start_model_read_ahead(trace, request):
    """On a slow drive, read the video model's files while the encoder computes.

    Speculative and bounded like the checkpoint reader: any failure leaves the
    model load exactly as before. Once per request."""
    cache = request.get('model_cache')
    if not cache or getattr(trace, 'model_read_ahead', None) is not None or 'model_read_ahead' in trace.data:
        return
    try:
        from .model_read_ahead import ModelReadAhead
        # Recorded before the thread starts: an interrupt during start() still finds it to close.
        reader = trace.model_read_ahead = ModelReadAhead(
            cache=cache, resident_blocks=request.get('model_resident_blocks'), headroom_bytes=request.get('model_headroom_bytes'),
            ram_budget_bytes=request.get('ram_budget_bytes'),
            budget_is_estimate=bool(request.get('ram_budget_is_estimate')))
        reader.start()
    except Exception as error:
        trace.data['model_read_ahead'] = dict(state='failed', reason=type(error).__name__ + ': ' + str(error))


def stop_model_read_ahead(trace):
    """Stop the model read-ahead, once, and keep what it read in the metrics."""
    reader = getattr(trace, 'model_read_ahead', None)
    if reader is not None and 'model_read_ahead' not in trace.data:
        trace.data['model_read_ahead'] = reader.close()


def h3_image_presentation(clip, prompt, paths):
    """Tokens of an H3 Image edit: per reference ``Picture N: `` and its vision block, then the prompt.

    The released H3 Image pipeline labels its references without the angle brackets the
    video model's presentation uses (the prompt still refers to them as ``<Picture N>``);
    the vision block, its tags and the prompt are the same. The images arrive already
    sized for the vision tower (short edge 1024, sides multiples of 32).
    """
    import numpy as np
    import torch
    from PIL import Image
    from comfy.text_encoders.minimax import VISION_START, VISION_END
    tokenizer = clip.tokenizer
    entries = []

    def add_text(text):
        batches = tokenizer.qwen3vl_32b.tokenize_with_weights(text, return_word_ids=False, disable_weights=True)
        if len(batches) != 1:
            raise ValueError('MiniMax H3 text segment exceeds the supported prompt length.')
        entries.extend(batches[0])

    for index, path in enumerate(paths):
        with Image.open(path) as image:
            pixels = torch.from_numpy(np.array(image.convert('RGB'))).float().div_(255)[None]
        add_text('Picture %d: ' % (index + 1))
        entries.extend([(VISION_START, 1.0), (tokenizer._vision_entry(pixels), 1.0), (VISION_END, 1.0)])
    add_text(prompt)
    return {'qwen3vl_32b': [entries]}


def _reserve(resident):
    """Non-local budget a pinning encoder leaves free; None without a resident bank (the default reserve)."""
    return resident.nonlocal_reserve() if resident is not None else None


def encode(args, request, resident=None, diagnostics=None):
    from .encoder_diagnostics import EncoderTrace
    trace = diagnostics or EncoderTrace(request, resident=resident is not None)
    if resident is not None and hasattr(resident, 'commit_cap'):
        # The retained models are counted against the commit headroom too: what does not fit beside it goes
        # (make_room) before the encoder is placed, instead of the encoder running the headroom out.
        import torch
        from .encoder_commit import live_cap
        resident.commit_cap = lambda: live_cap(torch, resident.gpu_budget or 0) if resident.gpu_budget else None
    try:
        metrics = _encode(args, request, resident, trace)
    except BaseException:
        stop_read_ahead(trace)
        stop_layer_window(trace)
        stop_model_read_ahead(trace)
        trace.finish(False)
        raise
    finally:
        if resident is not None and hasattr(resident, 'commit_cap'):
            resident.commit_cap = None
    stop_read_ahead(trace)
    stop_model_read_ahead(trace)
    result = trace.finish(True, metrics)
    if not args.check_library and not request.get('idle_preload'):
        print(json.dumps({'event': 'encoder_complete', **result}), flush=True)
    return result


def _encode(args, request, resident, trace):
    loading = trace.data
    def phase(name, **metrics):
        trace.stage(name, **metrics)
        if args.check_library:
            from .install_activity import step
            labels = {'encoder_torch_import': 'Runtime libraries importing',
                      'encoder_options': 'Encoder configuring', 'encoder_native_import': 'Encoder importing'}
            if name in labels:
                step(labels[name])
        if name in ('encoder_oom', 'encoder_retry'):
            print(json.dumps(dict(event=name, attempt=len(loading.get('encoder_attempts', [])))), flush=True)
        if name == 'encoder_oom' and request.get('metrics') and request.get('diagnostic_output'):
            from .support_report import write_encoder_retry
            write_encoder_retry(request['diagnostic_output'], loading,
                                index=len(loading.get('encoder_attempts', [])))

    phase('encoder_torch_import')
    from .paths import comfy_root
    args.comfy_root = args.comfy_root or Path(request.get('comfy_root') or comfy_root())
    idle = request.get('idle_preload') is True
    if idle and resident is None:
        raise ValueError('GPU preloading requires the managed resident worker')
    prompt = request.get('prompt', 'library check')
    if not isinstance(prompt, str) or not (prompt.strip() or request.get('allow_empty_prompt') is True):
        raise ValueError('A nonempty prompt is required')
    started = time.perf_counter()
    import torch
    torch.set_num_threads(8)
    torch.set_grad_enabled(False)
    if resident is not None and not idle:
        # The guard counts the whole session, retained engine weights included,
        # from the first sample; free host room before CUDA setup, not after.
        resident.make_room('encoder', 0, ram_need=8*2**30)
    phase('encoder_cuda_setup')
    if idle:
        from .idle_encoder import gpu_preload_budget
        free, total = torch.cuda.mem_get_info()
        decision = gpu_preload_budget(resident.gpu_budget, request.get('idle_resources'),
            free=free, total=total, reserved=torch.cuda.memory_reserved())
        request['idle_resource_decision'] = decision
        resident.configure(decision['budget_bytes'], resident.ram_budget,
                           gpu_reserve=decision['system_reserve_bytes'])
        request['gpu_budget_gb'] = decision['budget_bytes'] / 1e9
        if decision['budget_bytes'] < 4e9 or Path(request['cancel']).exists():
            return dict(state='skipped', resource_decision=decision,
                        reason='Foreground work or insufficient live memory for idle preloading')
    phase('encoder_options')
    from .encoder_source import ensure
    ensure(args.comfy_root)
    sys.path.insert(0, str(args.comfy_root.resolve()))
    import comfy.options
    comfy.options.enable_args_parsing()
    # The child has no UI cache, custom-node initialization or HTTP server.
    sys.argv = [str(args.comfy_root / 'main.py'), '--cache-none', '--disable-all-custom-nodes',
                '--disable-dynamic-vram', '--disable-comfy-compiler', '--disable-cuda-graphs']
    if getattr(torch.version, 'hip', None):
        sys.argv += ['--disable-pinned-memory']
    budget = request.get('gpu_budget_gb')
    reserve_gib = None
    phase('encoder_cuda_setup')
    if budget is not None:
        budget = float(budget)
        if budget < 4:
            raise ValueError('GPU budget must be at least 4 decimal GB')
        available, total = torch.cuda.mem_get_info()
        # A budget above the device's capacity is the automatic policy on a
        # large card, not a bad request: an H200's own plan is about 145 GB and
        # a fixed 128 GB ceiling refused the request before encoding started.
        # Clamp to the capacity the reserve is computed against.
        budget = min(budget, total / 1e9)
        # Windows commit backs the card's allocations: the encoder is placed within the headroom, and the layers
        # beyond it stream from the checkpoint (not charged to commit) instead of taking the headroom to the guard.
        from .encoder_commit import live_cap
        commit_cap = live_cap(torch, budget * 1e9)
        if commit_cap is not None:
            loading['encoder_commit_gpu_cap_bytes'] = commit_cap
            budget = commit_cap / 1e9
        # Let the native model manager leave space for CUDA and live activations.
        # This is placement guidance, not an enforced capacity result.
        reserve_gib = max(0.5, (available - budget * 1e9 + 1e9) / 2**30)
        sys.argv += ['--reserve-vram', str(reserve_gib)]
    phase('encoder_path_config')
    import folder_paths
    from utils.extra_config import load_extra_path_config
    if request.get('model_paths'):
        load_extra_path_config(request['model_paths'])
    phase('encoder_native_import')
    import comfy.sd
    if args.check_library:
        forbidden = {'nodes', 'server', 'execution'} & set(sys.modules)
        if forbidden:
            raise RuntimeError('Unexpected application modules: ' + repr(forbidden))
        print(json.dumps({'native_encoder_library_import': True, 'application_modules_loaded': [],
                          'torch': str(torch.__version__), 'source': str(args.comfy_root)}), flush=True)
        from .install_activity import step
        step('Encoder ready')
        return
    phase('encoder_media_prepare')
    keyframes = request.get('keyframes')
    images = None
    normalized = None
    media_kwargs = {}
    task = 't2va'
    early_reference = None
    if request.get('media'):
        from .media_request import task_for, reference_stages
        from .media_encoding import prepare
        stages = reference_stages(request['media'])
        early = [dict(reference_index=i, early_steps=row['early_steps'])
                 for i, row in enumerate(request['media'].get('references', [])) if 'early_steps' in row]
        if early:
            early_reference = dict(version=1, early_steps=early, conditions=[])
        task = task_for(stages[0][1])
        if task != 't2va':
            normalized, media_kwargs = prepare(stages[0][1], request['geometry'], Path(request['output']).parent / 'media')
            # Saved with the conditioning, so a reused input cache still reports them.
            loading['reference_trims'] = [row['trimmed'] for row in normalized if row.get('trimmed')]
    if keyframes is not None:
        if not isinstance(keyframes, dict) or set(keyframes) != {'first', 'last'}:
            raise ValueError('FL2VA encoding requires keyframes.first and keyframes.last')
        if not request.get('base'):
            raise ValueError('FL2VA encoding requires the H3 base for VAE conditioning')
        from PIL import Image
        from .paths import vdn_root
        sys.path.insert(0, str(vdn_root()))
        from src.inference.encode_keyframes import put_on_canvas
        with Image.open(keyframes['first']) as first, Image.open(keyframes['last']) as last:
            images, height, width = put_on_canvas([first, last])
    from freevideo_engine.conditioning import to_cache
    phase('encoder_lookup')
    name = request.get('encoder', 'qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors')
    path, loading['checkpoint'] = resolve_encoder(folder_paths, name)
    print(json.dumps({'event': 'encoder_cache_lookup', 'encoder': name}), flush=True)
    phase('encoder_load')
    # Same native loader and model type as CLIPLoader; CPU initialization prevents
    # eager full-GPU loading before the native memory planner runs.
    clip = None
    if resident is not None:
        from .resident_models import file_identity, key
        encoder_key = key(dict(file=file_identity(path), library=str(args.comfy_root.resolve()), type='MINIMAX'))
        clip = resident.take('encoder', encoder_key)
        estimated = Path(path).stat().st_size * 1.4 + 2*2**30
        if not idle and clip is None:
            # Measured: a cold encoder load peaks near 8 GiB of guarded host memory
            # (7.7 GiB PSS); retained engine weights must make room for that.
            resident.make_room('encoder', min(resident.gpu_budget, estimated), model=clip, ram_need=8*2**30)
        elif idle and (Path(request['cancel']).exists() or not resident.ram_fits() or resident.available() < 2*2**30):
            return dict(state='skipped', reason='No spare live memory, or a foreground request arrived')
        import comfy.model_management
        real_free = torch.cuda.mem_get_info()[0] + torch.cuda.memory_reserved() - torch.cuda.memory_allocated()
        reserve_gib = max(.5, (real_free - resident.available() + 1e9) / 2**30)
        comfy.model_management.EXTRA_RESERVED_VRAM = reserve_gib * 2**30
    encoder_cache_hit = clip is not None
    loading['resident_encoder_cache_hit'] = encoder_cache_hit
    if clip is None:
        from .encoder_checkpoint import load_clip
        print(json.dumps({'event': 'encoder_load_start', 'encoder': name}), flush=True)
        from .idle_encoder import PreloadCancelled
        try:
            clip = load_clip(ckpt_paths=[path], embedding_directory=folder_paths.get_folder_paths('embeddings'),
                             clip_type=comfy.sd.CLIPType.MINIMAX, model_options={'initial_device': torch.device('cpu')},
                             progress=phase, check=cancel_check(request['cancel']) if idle else None)
        except PreloadCancelled:
            # A speculative build stopped on the CPU, between layers: nothing reached the card or the cache, and the
            # partial model goes now rather than with the process.
            import gc
            gc.collect()
            result = dict(success=True, state='cancelled', stage='encoder_construct',
                          reason='New foreground work takes priority',
                          elapsed_seconds=time.perf_counter() - started)
            save(request['metrics'], result)
            print(json.dumps(dict(event='encoder_prewarm_complete', **result)), flush=True)
            return result
    else:
        loading['checkpoint']['state'] = 'resident_reuse'
        print(json.dumps({'event': 'encoder_cache_hit', 'encoder': name, 'gpu_ready': encoder_on_gpu(clip)}), flush=True)
    if resident is not None:
        resident.put('encoder', encoder_key, clip)
    if idle:
        from .encoder_pinning import readonly_pinning
        import comfy.model_management as memory
        phase('encoder_idle_preload')
        with readonly_pinning(torch, memory, nonlocal_reserve_bytes=_reserve(resident)):
            result = preload(clip, request, resident)
        if result.get('state') in ('cancelled', 'released'):
            # The bank dropped the unfinished placement while this frame (and preload's) still held the encoder, so
            # its weights outlived that cache release: free them now, or the card keeps memory nobody uses and the
            # next process on it plans around it.
            del clip
            import gc
            gc.collect()
            torch.cuda.empty_cache()
        return result
    gpu_ready_at_start = encoder_on_gpu(clip)
    loading['resident_encoder_gpu_ready_at_start'] = gpu_ready_at_start
    load_seconds = time.perf_counter() - started
    phase('encoder_tokenize', load_seconds=load_seconds)
    # Call the native encoder library directly. Importing nodes would load the
    # ComfyUI application/API graph, which independent Engine requests do not use.
    encode_started = time.perf_counter()
    vision_kwargs = dict(media_kwargs)
    if images is not None:
        import numpy as np
        vision_kwargs['images'] = [torch.from_numpy(np.array(image)).float().div_(255)[None] for image in images]
    print(json.dumps({'event': 'encoder_tokenize_start'}), flush=True)
    if request.get('h3_image_references'):
        tokens = h3_image_presentation(clip, prompt, request['h3_image_references'])
    else:
        from .media_encoding import engine_audio_tags
        tokens = clip.tokenize(engine_audio_tags(prompt, vision_kwargs.get('minimax_ref_items')), **vision_kwargs)
    from .encoder_memory import token_counts
    loading['token_summary'] = token_counts(tokens)
    tokenize_seconds = time.perf_counter() - encode_started
    from contextlib import contextmanager, nullcontext
    from .encoder_workspace import (LOW_MEMORY_CHUNK, WHOLE_BLOCK_TOKENS, SharedMemorySpill, SpillGuard, Workspace, adapter_reader,
                                    dedicated_room, input_size, make_room, plan)
    size = loading['encoder_input'] = input_size(tokens)
    workspace = Workspace.for_encoder(torch, path)
    reader = adapter_reader()
    guard = SpillGuard(torch, reader)
    current = {}
    # What this process may hold under FreeVideo's plan, beside the physical room.
    budget_bytes = int(float(request['gpu_budget_gb']) * 1e9) if request.get('gpu_budget_gb') else None

    if resident is not None and encoder_cache_hit:
        resident.encoder_room(clip, tokens, estimated)
        loading['resident_admission'] = list(resident.decisions)
        real_free = torch.cuda.mem_get_info()[0] + torch.cuda.memory_reserved() - torch.cuda.memory_allocated()
        comfy.model_management.EXTRA_RESERVED_VRAM = max(.5*2**30, real_free - resident.available() + 1e9)
    # Time the loader the native encode path itself invokes. Wrapping it keeps
    # call order, token-dependent memory planning and arithmetic unchanged.
    native_load = clip.load_model
    transfer_seconds = [0.]
    checkpoint_paths = [path]
    def timed_load(*values, **kwargs):
        phase('encoder_device_load', load_seconds=load_seconds)
        # A retry copies the encoder again: the model's reader, started after
        # the first copy, ends first and is not started a second time.
        stop_model_read_ahead(trace)
        if not encoder_cache_hit:
            # Only for the copy: reads that overlapped the library import or
            # the model's construction slowed them (see encoder_read_ahead).
            start_read_ahead(trace, path, request)
        print(json.dumps({'event': 'encoder_device_reuse' if encoder_on_gpu(clip) else 'encoder_device_load_start'}), flush=True)
        tick = time.perf_counter()
        import comfy.model_management as memory
        if current.get('need') is not None:
            # The native planner keeps 0.8 GiB beside the reserve; leave this attempt's room.
            memory.EXTRA_RESERVED_VRAM = max(memory.EXTRA_RESERVED_VRAM, current['need'] - int(.8 * 2**30))
        result = native_load(*values, **kwargs)
        torch.cuda.synchronize()
        stop_read_ahead(trace)
        if not encoder_cache_hit:
            start_model_read_ahead(trace, request)
        transfer_seconds[0] += time.perf_counter() - tick
        phase('encoder_page_release', device_load_seconds=transfer_seconds[0])
        # The checkpoint's pages are dead weight once its weights are on the
        # device, and they are the encoder's whole host footprint. Measured on
        # an H200 at three GPU budgets, the split of the encoder's own resident
        # memory after this load:
        #
        #   budget  6.45 GiB   7.82 GiB total = 5.88 mapped + 1.94 anonymous
        #   budget  9.50 GiB  11.06 GiB total = 8.51 mapped + 2.54 anonymous
        #   budget   120 GiB  17.85 GiB total = 15.00 mapped + 2.84 anonymous
        #
        # So the model's real hold is under 3 GiB and the rest is clean file
        # cache the transfer walked through. A guard that credits clean pages
        # sees past it, but a hard cgroup or commit limit does not wait for
        # reclaim: a 10 GiB limit killed the encoder at 9.84 GiB with zero
        # disk reads recorded. Advise those pages away, as the transformer's
        # streamed reader already does for its own weights. Anything still
        # mapped and needed refaults from an immutable read-only file; that
        # costs a read, where keeping it costs the request.
        #
        # It has to be madvise on the mapping, not fadvise on the file:
        # fadvise only drops pages no process maps, and a tensor maps these
        # for as long as it exists. Advising the file moved the resident total
        # by 0.00 GiB at all three budgets. Advising the mapping moved it from
        # 7.82 to 2.33 GiB at the 6.45 GiB budget, 6.10 to 3.46 at 9.50, and
        # 9.44 to 2.91 at 120 -- in every case down to the model's real hold
        # plus 0.39 GiB of mapping.
        from .encoder_checkpoint import release_mapped_pages
        released = release_mapped_pages(checkpoint_paths)
        if released:
            print(json.dumps(dict(event='encoder_pages_released', **released)), flush=True)
        if current.get('need') is not None:
            # cudaMemGetInfo can promise room the WDDM budget does not have; check what is
            # really free and move weights back to host memory until the forward fits.
            room = make_room(clip.patcher, torch, current['need'], reader, budget_bytes)
            loading.setdefault('encoder_workspace', []).append(dict(current['plan'], mode=current['mode'], **room))
        guard.arm()
        from .encoder_memory import snapshot
        phase('encoder_compute', load_seconds=load_seconds, device_load_seconds=transfer_seconds[0],
              gpu=snapshot(torch, clip, memory, windows_memory=True))
        print(json.dumps({'event': 'encoder_compute_start'}), flush=True)
        if not encoder_cache_hit:
            start_layer_window(trace, clip, path)
        return result
    @contextmanager
    def attempt(index, failure):
        # Room is planned against what this device can give the encoder with none of its weights loaded.
        capacity = dedicated_room(torch, reader, budget_bytes) + int(clip.patcher.loaded_size())
        mode, need, details = plan(workspace, size, capacity, index, current.get('mode') if failure else None)
        current.update(mode=mode, need=need, plan=details)
        from .encoder_lowmem import low_memory
        if mode == 'blocks':
            phase('encoder_low_memory', **details)
            context = low_memory(clip.cond_stage_model, LOW_MEMORY_CHUNK)
        elif size['sequence'] >= WHOLE_BLOCK_TOKENS:
            # One block: the whole sequence at once, without the native dense T x T mask.
            context = low_memory(clip.cond_stage_model, 1 << 30)
        else:
            context = nullcontext()
        from .encoder_precision import bf16_language_model
        try:
            # BF16, as the official pipeline runs this encoder (ComfyUI's base runs it in FP32).
            with context, bf16_language_model(clip.cond_stage_model):
                yield
            workspace.learn(mode, size, guard.used(), spilled=guard.spill is not None)
        except SharedMemorySpill as error:
            workspace.learn(mode, size, error.used_bytes, spilled=True)
            raise
        finally:
            guard.disarm()

    # A fresh worker after a lost CUDA context (see encoder_retry) leaves the checkpoint's
    # read-only pages unregistered and one more GiB of the card free. Values do not change.
    register = request.get('readonly_registration') is not False
    extra_reserve = request.get('extra_reserve_gib')
    if type(extra_reserve) in (int, float) and extra_reserve > 0:
        import comfy.model_management as _reserve_manager
        _reserve_manager.EXTRA_RESERVED_VRAM += int(extra_reserve * 2**30)
        loading['extra_reserve_gib'] = float(extra_reserve)
    loading['readonly_registration'] = register
    clip.load_model = timed_load
    try:
        from .encoder_memory import encode_with_recovery
        from .encoder_pinning import readonly_pinning
        import comfy.model_management as memory
        from .encoder_progress import layer_progress
        with readonly_pinning(torch, memory, nonlocal_reserve_bytes=_reserve(resident), register=register), \
                layer_progress(clip.cond_stage_model):
            encoded, attempts = encode_with_recovery(clip, tokens, memory, torch, phase, max_attempts=4,
                                                     attempt=attempt)
        loading['encoder_attempts'] = attempts
        if early_reference is not None:
            # Reuse this loaded Qwen instance, its precision and recovery policy.
            # Re-tokenize: removing visual rows alone does not remove VL features.
            from .media_encoding import engine_audio_tags, reference_options
            extra_started = time.perf_counter()
            for step, stage_media in stages[1:]:
                stage_options = reference_options(normalized, media_kwargs, step)
                tokens = clip.tokenize(engine_audio_tags(prompt, stage_options.get('minimax_ref_items')), **stage_options)
                size = input_size(tokens)
                current.clear()
                with readonly_pinning(torch, memory, nonlocal_reserve_bytes=_reserve(resident), register=register), \
                        layer_progress(clip.cond_stage_model, 'encoder_compute_reference'):
                    stage_encoded, stage_attempts = encode_with_recovery(
                        clip, tokens, memory, torch, phase, max_attempts=4, attempt=attempt)
                stage_task = task_for(stage_media)
                stage_value = to_cache(stage_encoded, prompt, task=stage_task)
                stage_value['task'] = stage_task
                early_reference['conditions'].append(dict(start_step=step, value=stage_value))
                loading.setdefault('early_reference_attempts', []).append(dict(start_step=step, attempts=stage_attempts))
                del stage_encoded
            torch.cuda.synchronize()
            loading['early_reference_extra_encode_seconds'] = time.perf_counter() - extra_started if stages[1:] else 0.
        # Finish async forward work at the existing conditioning boundary, so
        # it is not attributed to packing/saving on the host.
        torch.cuda.synchronize()
        from .encoder_memory import release_cast_buffers, snapshot
        loading['cast_buffers'] = release_cast_buffers(memory, torch)
        phase('encoder_conditioning_pack', gpu=snapshot(torch, clip, memory, windows_memory=True))
    finally:
        del clip.load_model
        stop_layer_window(trace)
        guard.disarm()
        if reader is not None:
            reader.close()
    del timed_load, native_load, attempt
    del tokens
    task = 'fl2va' if images is not None else 'ref2va' if request.get('h3_image_references') else task
    value = to_cache(encoded, prompt, task=task)
    value['task'] = task
    if early_reference is not None:
        value['early_reference'] = early_reference
    torch.cuda.synchronize()
    prompt_encode_seconds = time.perf_counter() - encode_started
    if request.get('release_gpu') and resident is not None:
        # The caller (a picture request) runs a different model next and needs the card: the encoder leaves
        # the GPU, staying resident in host memory when that fits, else it is dropped.
        import comfy.model_management as _memory
        from .resident_models import GiB as _GiB
        from .resident_models import gpu_bytes as _gpu_bytes
        # The weights copy back to host memory beside the picture model's own host weights (about 21 GiB).
        if resident.ram_fits(_gpu_bytes(clip) + 21 * _GiB + 8 * _GiB):
            _memory.unload_all_models()
            _memory.soft_empty_cache()
            print(json.dumps({'event': 'encoder_left_gpu', 'kept_in_ram': True,
                              'gpu_allocated_gib': round(torch.cuda.memory_allocated() / _GiB, 2),
                              'gpu_reserved_gib': round(torch.cuda.memory_reserved() / _GiB, 2)}), flush=True)
        else:
            resident.drop('encoder', 'Picture request needs the card and host memory cannot hold the encoder')
            # The local reference would keep the weights on the card.
            clip = None
            import gc as _gc
            _memory.unload_all_models()
            _gc.collect()
            _memory.soft_empty_cache()
            print(json.dumps({'event': 'encoder_left_gpu', 'kept_in_ram': False,
                              'gpu_allocated_gib': round(torch.cuda.memory_allocated() / _GiB, 2),
                              'gpu_reserved_gib': round(torch.cuda.memory_reserved() / _GiB, 2)}), flush=True)
    elif request.get('empty_cache') and resident is not None:
        # The encoder stays on the card for the next picture; the picture plans with the working memory it used.
        import comfy.model_management as _memory
        _memory.soft_empty_cache()
    # Keyframe and reference-media encoding read the drive themselves.
    stop_model_read_ahead(trace)
    keyframe_metrics = {}
    if images is not None:
        phase('keyframe_vae')
        import gc
        import comfy.model_management
        del clip, encoded, vision_kwargs
        if resident is None:
            comfy.model_management.unload_all_models()
        gc.collect()
        comfy.model_management.soft_empty_cache()
        from .input_cache import digest
        from .media_encoding import _latent_cache, _cached_latent, _remember_latent, make_latent_cache_key
        # Only a request that names a cache root caches; profiling runs stay uncached.
        cache = None
        if request.get('reference_latent_cache'):
            try:
                cache = _latent_cache(request['reference_latent_cache'], request['base'], 'cuda')
            except Exception:
                cache = None
        conditions = [None, None]
        keys = []
        files = [keyframes['first'], keyframes['last']]
        working_dir = Path(request['output']).parent / 'media'
        working_dir.mkdir(parents=True, exist_ok=True)
        for idx, img_file in enumerate(files):
            c_hash = digest(img_file)
            k = make_latent_cache_key(
                content_hash=c_hash,
                width=width,
                height=height,
                frames=1,
                crop_mode='put_on_canvas_first' if idx == 0 else 'put_on_canvas_last',  # stretched vs cropped
                base=request['base'],
                device='cuda',
                dtype='float32',
            )
            keys.append(k)
            if cache is not None:
                latent = _cached_latent(cache, k, working_dir)
                if latent is not None:
                    conditions[idx] = latent
        if any(c is None for c in conditions):
            from diffusers.modular_pipelines.minimax_h3.encoders import encode_vae_condition
            from .vae_weights import load_video_encoder
            from src.inference.render import PIXEL_MEAN, PIXEL_STD
            vae_started = time.perf_counter()
            if request.get('metrics'):
                save(request['metrics'], {**loading, 'success': False, 'phase': 'keyframe_vae',
                                         'load_seconds': load_seconds, 'prompt_encode_seconds': prompt_encode_seconds})
            # Only the encoder is read; the decoder in the shared shards is skipped.
            vae = (resident.input_video_encoder(request['base'], dict(width=width, height=height))
                   if resident is not None else load_video_encoder(request['base'])[0])
            torch.cuda.synchronize()
            keyframe_metrics['keyframe_vae_load_seconds'] = time.perf_counter() - vae_started
            vae_started = time.perf_counter()
            with torch.no_grad():
                for idx, (img, cond) in enumerate(zip(images, conditions)):
                    if cond is None:
                        cond = encode_vae_condition(vae,
                            torch.from_numpy(np.array(img)).to('cuda').permute(2, 0, 1)[None, :, None],
                            PIXEL_MEAN, PIXEL_STD, 42).cpu()
                        conditions[idx] = cond
                        if cache is not None:
                            _remember_latent(cache, keys[idx], cond, working_dir)
            torch.cuda.synchronize()
            keyframe_metrics['keyframe_vae_encode_seconds'] = time.perf_counter() - vae_started
            del vae
            gc.collect()
            comfy.model_management.soft_empty_cache()
        else:
            print(json.dumps({'event': 'keyframe_vae_cache_hit'}), flush=True)
            keyframe_metrics['keyframe_vae_load_seconds'] = 0.
            keyframe_metrics['keyframe_vae_encode_seconds'] = 0.
        value.update(keyframe_anchors=['first', 'last'], condition_latents=conditions,
                     keyframe_files=[keyframes['first'], keyframes['last']], width=width, height=height)
        from .keyframes import validate_conditioning
        validate_conditioning(value['prompt_embeds'], value['text_token_tags'],
                              (value['keyframe_anchors'], conditions), 'fl2va', width, height)
    if normalized is not None:
        phase('media_vae')
        import gc
        import comfy.model_management
        del clip, encoded, vision_kwargs, media_kwargs
        if resident is None:
            comfy.model_management.unload_all_models()
        gc.collect()
        comfy.model_management.soft_empty_cache()
        from .paths import add_vdn
        add_vdn()
        from .media_encoding import encode_latents
        tick = time.perf_counter()
        info = encode_latents(normalized, value, request['base'], request['geometry'], resident=resident,
                              cache_root=request.get('reference_latent_cache'))
        keyframe_metrics.update(media_vae_encode_seconds=time.perf_counter() - tick, conditioning_info=info)
        task = info['task']
    elif early_reference is not None:
        from .media_conditioning import describe
        keyframe_metrics['conditioning_info'] = describe(value, **{
            k: request['geometry'][k] for k in ('width', 'height', 'frames')})
    phase('encoder_save')
    output = Path(request['output'])
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix('.partial')
    torch.save(value, temporary)
    temporary.replace(output)
    from .input_cache import used as cache_receipts
    metrics = {'scope': 'Native H3 encoder library in an isolated worker; no UI/server',
               # The cached latents this request read or wrote, so deleting the work removes what only it used.
               'cache_receipts': cache_receipts(),
               **loading,
               'resident_encoder_cache_hit': encoder_cache_hit,
               'resident_encoder_gpu_ready_at_start': gpu_ready_at_start,
               'encoder': str(Path(path).resolve()), 'precision': 'native shared NVFP4 checkpoint',
               'initial_device': 'cpu', 'reserve_vram_gib': reserve_gib,
               'load_seconds': load_seconds, 'work_seconds': time.perf_counter() - started,
               'prompt_encode_seconds': prompt_encode_seconds, **keyframe_metrics,
               'tokenize_seconds': tokenize_seconds,
               'device_load_seconds': transfer_seconds[0],
               'encoder_compute_seconds': max(0., prompt_encode_seconds - tokenize_seconds - transfer_seconds[0]),
               'task': task,
               'conditioning_shape': list(value['prompt_embeds'].shape), 'output': str(output),
               'torch_peak_allocated_bytes': torch.cuda.max_memory_allocated(),
               'torch_peak_reserved_bytes': torch.cuda.max_memory_reserved(), 'success': True}
    return metrics


if __name__ == '__main__':
    main()

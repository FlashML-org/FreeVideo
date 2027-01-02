"""Isolated interactive worker; keeps compatible idle models until memory is needed."""
import argparse
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import gc
import json
import os
from pathlib import Path
import sys
import time
import traceback
import types

from . import start_times
from .resident_process import serve


class SessionStream:
    """Standard output or error of the session: what is written goes to the log of the request it serves now.

    A library's log handler keeps the stream (diffusers also its flush) it found when it was imported. Were that one
    request's own file, each of its messages in a later request would be lost and leave a "Logging error" stack in the log."""

    def __init__(self):
        self.point(None)

    def point(self, target):
        # The file's own write, not one that forwards to it: print writes a line and its end apart, and only with the
        # file's own can no other thread's print come between the two.
        self.target = target
        self.write = target.write if target is not None else len

    def flush(self):
        if self.target is not None:
            self.target.flush()

    def __getattr__(self, name):   # everything else, such as fileno or encoding, is the file's own
        return getattr(self.__dict__.get('target'), name)


OUTPUT, ERRORS = SessionStream(), SessionStream()


@contextmanager
def request_log(path):
    """The request's log, as standard output and error; between two requests both write to the process's own."""
    with Path(path).open('w', encoding='utf-8', buffering=1) as log:
        own = sys.stdout, sys.stderr
        OUTPUT.point(log)
        ERRORS.point(log)
        try:
            with redirect_stdout(OUTPUT), redirect_stderr(ERRORS):
                yield log
        finally:
            OUTPUT.point(own[0])
            ERRORS.point(own[1])


def _rss_bytes():
    """Anonymous memory of this process (Linux): resident pages minus file-backed ones, which free memory already counts.
    None where /proc is absent."""
    try:
        with open('/proc/self/statm') as handle:
            fields = handle.read().split()
        return max(0, int(fields[1]) - int(fields[2])) * os.sysconf('SC_PAGE_SIZE')
    except (OSError, ValueError, IndexError):
        return None


def worker_snapshot(bank, allocator):
    """What the planner may credit: the bank's idle models plus this process's own memory."""
    result = bank.snapshot() if bank is not None else dict(reclaimable_gpu_bytes=0, reclaimable_ram_bytes=0, gpu_uuid=None, models=[])
    return dict(result, process_rss_bytes=_rss_bytes(), **worker_greeting(allocator))


def worker_greeting(allocator):
    """What a controller needs to know before it asks for anything; none of it is measured."""
    return dict(allocator_config=allocator, capabilities=['encoder-weight-preload', 'engine-preload'])


def preload(request, bank, torch):
    """A warm-up's video model with the last video's settings (see engine_preload); nothing is sampled."""
    from . import engine_preload, lean_imports
    from .engine_preload import place
    from .monitoring import save
    lean_imports.engine()
    from .runtime import Engine
    bank.configure(request['gpu_budget_bytes'], request.get('ram_budget_bytes'),
                   ram_budget_is_estimate=request.get('ram_budget_is_estimate') is True)
    allocation = request['gpu_budget_bytes']
    if request.get('sampling_gpu_limit_bytes'):
        allocation = min(allocation, request['sampling_gpu_limit_bytes'])
    cancel = Path(request['cancel']) if request.get('cancel') else None
    # A picture or a video that needs the card touches this file: the load stops between two blocks, not after all.
    stopping = dict(should_stop=cancel.exists) if cancel is not None else {}
    factory = lambda: Engine(request['cache'], input_cache_dir=request.get('input_cache_dir'),
                             gpu_allocation_bytes=int(allocation), **stopping,
                             **dict(request['engine_options'], canvas=request.get('geometry')))
    from .image_gen.card_room import idle_free
    free = idle_free(torch) + torch.cuda.memory_reserved() - torch.cuda.memory_allocated()
    stopped = None
    try:
        result = place(request, bank, factory, free_bytes=free, host_fits=bank.ram_fits)
    except engine_preload.LoadCancelled as error:
        stopped = error
        result = dict(state='cancelled', reason=str(error))
    if stopped is not None:
        import gc
        from .failure_cleanup import forget_shared_input, release_exception_frames
        from .torch_compat import empty_host_cache
        release_exception_frames(stopped)
        del stopped
        forget_shared_input()
        gc.collect()
        torch.cuda.synchronize()
        torch.cuda.empty_cache()
        empty_host_cache(torch)
    print(json.dumps(dict(event='video_model_preload', **result)), flush=True)
    save(Path(request['metrics']), dict(result, success=True))


def remember(request, bank, allocator):
    """After a whole video: what its video model was built from, for the next warm-up (engine_preload)."""
    from .engine_preload import remember as keep
    keep(request, bank.engine_card_bytes, allocator)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--endpoint', type=Path, required=True)
    args = parser.parse_args()
    bank = None
    allocator = None
    waiting = []    # what the last request left to do once its answer is out

    def snapshot():
        return worker_snapshot(bank, allocator)
    snapshot.greeting = lambda: worker_greeting(allocator)

    def run(message):
        nonlocal bank, allocator
        started = time.perf_counter()
        command = message['argv']
        module = command[command.index('-m')+1]
        if module not in ('freevideo_engine.worker', 'freevideo_engine.encode_worker'):
            raise ValueError('Only the engine and native encoder use the resident worker')
        request = json.loads(Path(command[command.index('--request')+1]).read_text(encoding='utf-8'))
        with request_log(message['log']) as log:
            if module == 'freevideo_engine.worker':
                # As a worker started for one request logs before torch loads
                # (see worker.py): the session has taken this request.
                print(json.dumps({'event': 'worker_start', 'pid': os.getpid(), 'epoch': time.time(),
                                  'resident': True}), flush=True)

            marked, used = started, start_times.spent()

            def stage(name, **more):
                nonlocal marked, used
                # The video worker's start-up has no other timing: a cold first
                # request spent 49 s here before the model began to load.
                if module == 'freevideo_engine.worker':
                    now, before, used = time.perf_counter(), used, start_times.spent()
                    # `seconds` counts from the start; `stage_seconds` is what this stage took.
                    print(json.dumps({'event': 'worker_stage', 'stage': name, 'seconds': now - started,
                                      'stage_seconds': now - marked, 'epoch': time.time(), **start_times.since(before, used), **more}), flush=True)
                    marked = now
            metrics = None
            diagnostics = None
            held = None
            try:
                if module.endswith('.encode_worker'):
                    from .encoder_diagnostics import EncoderTrace
                    diagnostics = EncoderTrace(request, resident=True)
                    diagnostics.stage('worker_import')
                selected = os.environ.get('PYTORCH_ALLOC_CONF', os.environ.get('PYTORCH_CUDA_ALLOC_CONF', ''))
                if allocator is not None and allocator != selected:
                    # Allocation strategy is process initialization state. Do
                    # not pretend environment changes reconfigure a live pool.
                    raise RuntimeError('Resident allocator configuration changed; restart the interactive session')
                allocator = selected
                if bank is None:
                    from .resident_models import ModelBank
                    bank = ModelBank()
                import torch
                torch.set_grad_enabled(False)
                stage('torch_import')
                # Here and not only in generate(): with the model already placed a video samples a second after
                # it starts, and its first step then waited for most of this.
                from .compiler_keys import prefetch_compiler_keys
                prefetch_compiler_keys()
                if diagnostics is not None:
                    diagnostics.stage('worker_cuda_setup')
                # An explicit benchmark cap belongs to its request. A cached
                # process must not silently carry that cap into a later job.
                from .room import allow
                allow(None, torch=torch)
                torch.cuda.reset_peak_memory_stats()
                stage('cuda_setup')
                from .processes import worker_signals
                with worker_signals():
                    if module.endswith('.worker') and request.get('engine_preload'):
                        preload(request, bank, torch)
                    elif module.endswith('.worker'):
                        from .lean_imports import compiled, engine
                        fresh = 'freevideo_engine.worker' not in sys.modules
                        generate = engine()
                        stage('engine_import', **(compiled() if fresh else {}))
                        bank.configure(request['gpu_budget_bytes'], request.get('ram_budget_bytes'),
                                       ram_budget_is_estimate=request.get('ram_budget_is_estimate') is True)
                        generate(request, resident=bank)
                        try:
                            remember(request, bank, allocator)
                        except Exception:
                            pass  # A preload that is not prepared only leaves the next video as before.
                        # Only a fully returned video is a success, including its
                        # final cleanup. Keep habit data inside this worker.
                        try:
                            bank.succeeded(request)
                        except Exception:
                            pass  # Optional observations cannot fail a finished video.
                        try:
                            bank.settle(float(request['engine_options'].get('pin_host_gb') or 0)*1e9)
                        except Exception:
                            pass  # Best-effort trimming cannot fail a finished video.
                        waiting.append(bank.tidy)
                        held = bank.snapshot()
                        if request.get('metrics'):
                            try:
                                from .monitoring import save
                                path = Path(request['metrics'])
                                metrics = json.loads(path.read_text(encoding='utf-8'))
                                metrics.update(resident_models=held, resident_admission=list(bank.decisions))
                                save(path, metrics)
                            except (OSError, ValueError, TypeError):
                                pass
                    else:
                        from .encode_worker import encode
                        bank.configure(request['gpu_budget_gb']*1e9, request.get('ram_budget_bytes'))
                        encode(types.SimpleNamespace(comfy_root=None, check_library=False), request,
                               resident=bank, diagnostics=diagnostics)
                print(json.dumps(dict(event='resident_models', **(bank.snapshot() if held is None else held))), flush=True)
                return 0
            except BaseException as error:
                if diagnostics is not None:
                    diagnostics.finish(False)
                from .app_control import annotate
                annotate(error)
                traceback.print_exc()
                from .adaptive import classify_failure, commit_exhausted, commit_limited_allocation, cuda_runtime_error
                failure = classify_failure(error)
                if request.get('metrics'):
                    from .monitoring import save
                    path = Path(request['metrics'])
                    try:
                        metrics = json.loads(path.read_text(encoding='utf-8'))
                    except (OSError, ValueError):
                        metrics = {}
                    failure = classify_failure(error, metrics)
                    from .runtime_libraries import mismatch, diagnose
                    if mismatch(error) and 'runtime_libraries' not in failure:
                        failure['runtime_libraries'] = diagnose()
                    metrics.update(success=False, error=repr(error), failure=failure,
                                   work_seconds=time.perf_counter()-started)
                    save(path, metrics)
                    if 'torch' in sys.modules and sys.modules['torch'].cuda.is_initialized():
                        from .encoder_memory import failure_resources
                        # The video worker already captured the endpoint before
                        # its cleanup. Do not overwrite it with a later reading.
                        retained = metrics.get('failure', {})
                        if not retained.get('gpu'):
                            retained.update(failure_resources(sys.modules['torch'], query_cuda=failure['kind'] != 'cuda_error'))
                        metrics['gpu'] = retained['gpu']
                    save(path, metrics)
                # Any CUDA runtime error except an allocation failure can leave
                # this context unusable, not only the known sticky ones. After
                # 1080p failed with "CUDA error: invalid argument" on an H2D
                # copy, the next request's text encoder in this same process
                # failed with the same error. A fresh worker costs a reload.
                if failure['kind'] == 'cuda_error' or cuda_runtime_error(error):
                    log.flush()
                    os._exit(74)
                # An exhausted Windows commit limit includes what this process
                # still holds, notably resident models charged by WDDM. Cleanup
                # cannot be trusted to return it, and every later request would
                # fail the same way. A fresh worker starts from zero.
                if commit_exhausted(error):
                    log.flush()
                    os._exit(75)
                # The same holds when the driver refuses a device allocation
                # for lack of commit while the card still has free memory: the
                # process keeps its charge and its mappings are unreliable.
                if commit_limited_allocation(error, failure):
                    log.flush()
                    os._exit(75)
                failed_error = error

            # ModelBank cannot own tensors held by an exception's traceback.
            # Leave the handler first, save diagnostics above, then destroy
            # failed frames before clearing models and allocator caches. Doing
            # this inside except left the old weights alive for the next job.
            from .failure_cleanup import forget_shared_input, left_on_card, release_exception_frames
            cleanup = {}
            try:
                cleanup['frames_cleared'] = release_exception_frames(failed_error)
                del failed_error
                forget_shared_input()
                if bank is not None:
                    bank.clear()
                gc.collect()
                torch = sys.modules.get('torch')
                if torch is not None and torch.cuda.is_initialized():
                    from .torch_compat import empty_host_cache
                    from .encoder_memory import snapshot as memory_snapshot
                    # Finish any pending transfers before recycling their
                    # pinned host storage for the next request.
                    torch.cuda.synchronize()
                    torch.cuda.empty_cache()
                    empty_host_cache(torch)
                    cleanup['after'] = memory_snapshot(torch, windows_memory=True)
                cleanup['complete'] = True
                cleanup['left_on_card'] = left_on_card(cleanup.get('after'))
            except Exception as cleanup_error:
                from .diagnostic_resources import exception_details
                cleanup.update(complete=False, errors=exception_details(cleanup_error))
            if metrics is not None:
                cleanup['before'] = metrics.get('failure', {}).get('gpu', {})
                metrics['failure_cleanup'] = cleanup
                save(path, metrics)
            print(json.dumps(dict(event='resident_failure_cleanup', **cleanup)), flush=True)
            if not cleanup['complete'] or cleanup['left_on_card']:
                # A failed cleanup must not admit another model over whatever
                # remains, nor may tensors nothing here can name any more. No
                # model is loaded at this point, so a fresh worker loses none.
                log.flush()
                os._exit(75)
            return 1

    def after():
        side = sys.modules.get('freevideo_engine.plugin_in_pass')
        if side is not None and side.LEFT:
            # A plugin's code failed in this process, or changed what holds for all of it: the next video gets a fresh one, and asks for it
            # at any moment. First of all therefore, and nothing is put in order here that goes with the process.
            sys.stdout.flush()
            os._exit(0)
        while waiting:
            try:
                waiting.pop()()
            except Exception:
                pass  # The video is finished and delivered.
    run.after = after

    def trim(message):
        """Give back every cached model except the roles named after --keep; the process and what it keeps stay."""
        command = message['argv']
        keep = set(command[command.index('--keep')+1:]) if '--keep' in command else set()
        if bank is not None:
            for role in list(bank.entries):
                if role not in keep:
                    bank.drop(role, 'Another model needs the card')
            gc.collect()
            torch = sys.modules.get('torch')
            if torch is not None and torch.cuda.is_initialized():
                torch.cuda.empty_cache()
            # Freed host memory goes back to the system: glibc keeps it, and an idle worker would hold gigabytes.
            try:
                import ctypes
                ctypes.CDLL('libc.so.6').malloc_trim(0)
            except (OSError, AttributeError):
                pass
        return 0
    serve(args.endpoint, run, snapshot, trim)


if __name__ == '__main__':
    main()

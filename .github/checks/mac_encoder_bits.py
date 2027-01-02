"""The Mac text encoder's product in slices gives the very same numbers however its working buffers are given back.

  python mac_encoder_bits.py [--cpu]      from a source folder of FreeVideo, with made-up weights of the real size (no model needed)

One 5120 x 25600 product in slices: as it is, then with buffers or file pages kept after each slice. The last line is RESULT; the exit code is 1
when a part failed, a result differs or MPS does not work here. --cpu only checks this script, its times mean nothing."""
import json, mmap, statistics, subprocess, sys, tempfile, time
from pathlib import Path
from types import SimpleNamespace
import torch
from safetensors.torch import save_file

CPU = '--cpu' in sys.argv; DEVICE = 'cpu' if CPU else 'mps'; LAYERS = 1 if CPU else 3; SCALE = 8 if CPU else 1
say = lambda name, **values: print(json.dumps(dict(name=name, **values)), flush=True)


def backend_of(gib):
    if CPU: return SimpleNamespace(device='cpu', synchronize=lambda: None, empty_cache=lambda: None, cached_bytes=lambda: 0)
    from freevideo_engine.backends import get_backend
    backend = get_backend('mps'); say('budget', **{k: v for k, v in backend.configure_budget(gib * 2**30, reserve_bytes=2**30).items() if isinstance(v, (int, bool, str))})
    return backend


FAILED = []


def works(folder):
    if CPU: return
    if not torch.backends.mps.is_available(): raise RuntimeError('MPS is not available')
    x = torch.ones(1024, 1024, device='mps')
    torch.mps.compile_shader('kernel void twice(device float* x [[buffer(0)]], uint i [[thread_position_in_grid]]) { x[i] *= 2; }').twice(x)
    if float((x @ x)[0, 0]) != 4096.: raise RuntimeError('MPS computes a wrong product')


def held(): return 0 if CPU else torch.mps.driver_allocated_memory()


def encode(folder):
    from freevideo_engine.macos_encoder import nvfp4_weight
    from freevideo_engine.macos_encoder_linear import linear_plan, sliced_linear
    decoder, backend = nvfp4_weight, backend_of(4)
    if not CPU: from freevideo_engine.backends.mps_nvfp4 import decode_weight as decoder
    rows, columns = 5120 // SCALE, 25600 // SCALE; path = Path(folder) / 'packed.bin'
    with path.open('wb') as file:
        for _ in range(rows // 128): file.write(torch.randint(0, 256, (128 * columns // 2,), dtype=torch.uint8).numpy().tobytes())
    with path.open('rb') as file: mapping = mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_COPY)
    weight = SimpleNamespace(_qdata=torch.frombuffer(mapping, dtype=torch.uint8).view(rows, columns // 2), _params=SimpleNamespace(transposed=False, orig_shape=(rows, columns),
        scale=torch.tensor(.01), block_scale=torch.full((rows, (columns // 16 + 3) // 4 * 4), .5)))
    x = torch.randn(1, 40, columns).to(DEVICE); plan = linear_plan(40, columns, rows, packed_columns=columns, packed_rows=rows); say('encode plan', **plan)
    drop = lambda: mapping.madvise(mmap.MADV_DONTNEED)
    kinds = {'as it is': (backend.empty_cache, drop), 'keep buffers': (lambda: None, drop), 'keep pages': (backend.empty_cache, lambda: None), 'keep both': (lambda: None, lambda: None)}
    from freevideo_engine.macos_encoder_linear import buffer_release
    from freevideo_engine.system import system_memory
    counted = {}; kinds['as the program does now'] = (buffer_release(backend, 1, lambda: system_memory()['available_bytes'], counted), drop)
    times, reads, first = {k: [] for k in kinds}, {k: [] for k in kinds}, None
    for turn in range(1 if CPU else 5):
        for kind in (list(kinds) if turn % 2 == 0 else list(kinds)[::-1]):
            backend.empty_cache(); drop(); spent = [0.]
            def load(start, stop):
                tick = time.perf_counter(); value = decoder(weight, torch.float32, DEVICE, row_range=(start, stop)); spent[0] += time.perf_counter() - tick; return value
            def after():
                for give_back in kinds[kind]: give_back()
            with torch.no_grad():
                backend.synchronize(); tick = time.perf_counter()
                out = sliced_linear(x, rows, plan['output_rows'], load, synchronize=backend.synchronize, release=after); times[kind].append(time.perf_counter() - tick)
            reads[kind].append(spent[0]); out = out.cpu(); first = out if first is None else first
            if not torch.equal(first, out): FAILED.append('encode %s: another result' % kind)
    say('given back', **counted)
    slices = -(-rows // plan['output_rows'])
    for kind in kinds: say('encode result', kind=kind, slices=slices, ms_per_slice=round(statistics.median(times[kind]) / slices * 1e3, 1), of_which_load_ms=round(statistics.median(reads[kind]) / slices * 1e3, 1))


if __name__ == '__main__':
    say('machine', torch=torch.__version__, mps=torch.backends.mps.is_available())
    with tempfile.TemporaryDirectory() as folder:
        for part in (works, encode):
            try: part(folder)
            except Exception as error:
                say(part.__name__ + ' failed', error='%s: %s' % (type(error).__name__, str(error)[:300])); FAILED.append(part.__name__)
                if part is works: break
    print('RESULT', 'FAILED: ' + '; '.join(FAILED) if FAILED else 'ok'); sys.exit(bool(FAILED))

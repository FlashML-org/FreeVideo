"""Two small Mac measurements with made-up weights of the real sizes (no model needed, about 2 GB of disk and memory).

  python bench.py [--cpu]      from a source folder of FreeVideo; --cpu only checks this script, its times mean nothing

The last line is RESULT; the exit code is 1 when a part failed, an output differs or MPS does not work here.
layers   one decoder layer read right after the system's file cache was emptied (sudo purge), and read again from the cache
decode   one clip of 15 tiles through LAYERS decoder layers: four tiles a layer, then all 15. The files are in the cache here, so
         the whole time only says whether the computing itself changes; what fewer reads save is counts x the seconds of "layers"
encode   one 5120 x 25600 encoder product in slices: as it is, then without giving buffers or file pages back after each slice
"""
import json, mmap, statistics, subprocess, sys, tempfile, time
from pathlib import Path
from types import SimpleNamespace
import torch
from safetensors.torch import save_file

CPU = '--cpu' in sys.argv; DEVICE = 'cpu' if CPU else 'mps'; LAYERS = 1 if CPU else 3; SCALE = 8 if CPU else 1
say = lambda name, **values: print(json.dumps(dict(name=name, **values)), flush=True)


def backend_of(gib):
    if CPU: return SimpleNamespace(device='cpu', synchronize=lambda: None, empty_cache=lambda: None)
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


def decode(folder):
    from diffusers.models.autoencoders.autoencoder_kl_minimax_h3 import AutoencoderKLMiniMaxH3 as VAE, MiniMaxH3VideoViTDecoder3d as Decoder
    from freevideo_engine.backends.mps_weights import load_group, release_group
    from freevideo_engine.macos_decode_tiles import TileDecoder
    class Small(torch.nn.Module):
        _split_tiles, _stitch_tiles, _blend, _decode_clip = VAE._split_tiles, VAE._stitch_tiles, VAE._blend, VAE._decode_clip
        def __init__(self):
            super().__init__(); self.use_tiling = True; self.spatial_compression_ratio = 16
            self.tile_sample_min_height = self.tile_sample_min_width = 256; self.tile_sample_min_overlap_height = self.tile_sample_min_overlap_width = 64
            self.post_quant_conv = torch.nn.Conv3d(24, 24, 1)
            self.decoder = Decoder(in_channels=24, out_channels=3, patch_size=16, patch_size_t=4, num_layers=LAYERS, num_attention_heads=32 // SCALE, attention_head_dim=64, num_register_tokens=4)
            self.eval().requires_grad_(False)
    torch.manual_seed(7); vae = Small(); specs, backend = [], backend_of(4)
    for index, block in enumerate(vae.decoder.transformer_blocks):
        for name in ('scale1', 'scale2'):
            if hasattr(block, name): torch.nn.init.normal_(getattr(block, name), .3, .1)
        path = Path(folder) / ('layer-%d.safetensors' % index); save_file({k: v.contiguous() for k, v in block.state_dict().items()}, path); specs.append((block, path, '', ())); release_group(block)
    vae.post_quant_conv.to(DEVICE); [m.to(DEVICE) for n, m in vae.decoder.named_children() if n != 'transformer_blocks']
    if hasattr(vae.decoder, 'register_tokens'): vae.decoder.register_tokens.data = vae.decoder.register_tokens.data.to(DEVICE)
    for name, value in list(vae.named_buffers()):
        parent, _, leaf = name.rpartition('.'); setattr(vae.get_submodule(parent) if parent else vae, leaf, value.to(DEVICE))
    z = torch.randn(1, 24, 7, 34, 60).to(DEVICE); kinds = dict(four=4, fit=15); times, outs, peak = {k: [] for k in kinds}, {}, {}
    cold, warm = [], []
    for _ in range(1 if CPU else 4):
        for block, path, prefix, _ in specs:
            for row in (cold, warm):
                if row is cold and not CPU: subprocess.run(['sudo', '-n', 'purge'], check=True)
                backend.synchronize(); tick = time.perf_counter(); size = load_group(block, [path], {}, prefix=prefix, device=DEVICE, linear_dtype=torch.float16)
                backend.synchronize(); row.append(time.perf_counter() - tick); release_group(block); backend.empty_cache()
    say('layers', cold_seconds=round(statistics.median(cold), 4), warm_seconds=round(statistics.median(warm), 4), file_mb=round(specs[0][1].stat().st_size / 1e6), loaded_mb=round(size / 1e6), each=len(cold))
    for kind in ('four', 'fit', 'fit', 'four', 'four', 'fit') if not CPU else ('four', 'fit'):
        owner = TileDecoder(vae, backend, list(specs), group_tiles=4); owner.group_tiles = kinds[kind]; seen = []
        backend.synchronize(); backend.empty_cache()
        hooks = [b.register_forward_hook(lambda *a: seen.append(held())) for b in vae.decoder.transformer_blocks]
        with torch.no_grad(), torch.autocast(DEVICE, dtype=torch.float16, cache_enabled=False), owner:
            tick = time.perf_counter(); out = owner._decode_clip(z).cpu(); times[kind].append(time.perf_counter() - tick)
        [h.remove() for h in hooks]; peak[kind] = max(seen + [peak.get(kind, 0)]); stats = owner.stats()
        same = torch.equal(outs.setdefault('first', out), out)
        if not same: FAILED.append('decode %s: other pixels' % kind)
        say('decode', kind=kind, seconds=round(times[kind][-1], 3), reads=stats['layer_loads'], read_seconds=round(stats['load_seconds'], 3), same_pixels=same, held_mb=round(peak[kind] / 1e6))
    say('decode result', layers=LAYERS, **{k + '_seconds': round(statistics.median(v), 3) for k, v in times.items()})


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
    slices = -(-rows // plan['output_rows'])
    for kind in kinds: say('encode result', kind=kind, slices=slices, ms_per_slice=round(statistics.median(times[kind]) / slices * 1e3, 1), of_which_load_ms=round(statistics.median(reads[kind]) / slices * 1e3, 1))


if __name__ == '__main__':
    say('machine', torch=torch.__version__, mps=torch.backends.mps.is_available())
    with tempfile.TemporaryDirectory() as folder:
        for part in (works, decode, encode):
            try: part(folder)
            except Exception as error:
                say(part.__name__ + ' failed', error='%s: %s' % (type(error).__name__, str(error)[:300])); FAILED.append(part.__name__)
                if part is works: break
    print('RESULT', 'FAILED: ' + '; '.join(FAILED) if FAILED else 'ok'); sys.exit(bool(FAILED))

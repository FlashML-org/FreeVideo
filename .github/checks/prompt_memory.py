"""How much memory the prompt model takes on a Mac, read whole (as now) and layer by layer, and whether both say the same.

prompt_memory.py WORK [--device mps|cpu]: stands small models up from the real configuration (4 and 8 language layers, 2 vision
blocks, random weights), loads each in a process of its own by each way, runs one prompt and 24 answers, and prints the
peak of the process and the digest of every step's output. Two sizes give the cost of a layer and the fixed part; the
figure for 36 layers is worked out from them, not measured. No Metal: CANNOT TELL (exit 3), never a pass.
"""
import gc, hashlib, json, os, subprocess, sys, threading, time
from pathlib import Path
HERE = Path(__file__).resolve().parent
LAYERS, REAL = (4, 8), 36


def config(layers):
    value = json.loads((HERE / 'prompt-model.json').read_text())
    value['text_config']['num_hidden_layers'] = layers
    value['vision_config'].update(depth=2, deepstack_visual_indexes=[0, 1])
    return value


def build(folder, layers):
    """A checkpoint of this many layers, written one tensor at a time so that building it needs no memory to speak of."""
    import struct
    import torch
    from accelerate import init_empty_weights
    from transformers import AutoConfig, Qwen3VLForConditionalGeneration
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'config.json').write_text(json.dumps(config(layers)))
    (folder / 'generation_config.json').write_text((HERE / 'prompt-model-generation.json').read_text())
    with init_empty_weights(include_buffers=False):
        model = Qwen3VLForConditionalGeneration._from_config(AutoConfig.from_pretrained(folder), dtype=torch.bfloat16)
    header, at, shapes = {'__metadata__': {'format': 'pt'}}, 0, []
    for name, value in model.named_parameters():
        if name == 'lm_head.weight':
            continue
        size = 2 * value.numel()
        header[name] = dict(dtype='BF16', shape=list(value.shape), data_offsets=[at, at + size])
        shapes.append(tuple(value.shape))
        at += size
    head = json.dumps(header).encode()
    head += b' ' * (-len(head) % 8)
    draw = torch.Generator().manual_seed(7)
    with open(folder / 'model.safetensors', 'wb') as out:
        out.write(struct.pack('<Q', len(head)) + head)
        for shape in shapes:
            tensor = torch.empty(shape, dtype=torch.float32).normal_(0, .02, generator=draw) if len(shape) > 1 else torch.ones(shape)
            out.write(tensor.to(torch.bfloat16).view(torch.int16).numpy().tobytes())
    return at


def footprint():
    if sys.platform == 'darwin':
        from freevideo_engine.macos_memory import process_footprint
        return process_footprint(os.getpid())
    rows = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    return 1024 * (int(rows['RssAnon'].split()[0]) + int(rows['RssShmem'].split()[0]))


def highest():
    """The kernel's own highest footprint of this process (rusage_info_v4), which samples can miss; None elsewhere."""
    if sys.platform != 'darwin':
        return None
    import ctypes
    room = (ctypes.c_uint64 * 64)()
    if ctypes.CDLL('/usr/lib/libproc.dylib').proc_pid_rusage(os.getpid(), 4, ctypes.byref(room)):
        return None
    return int(room[2 + 28])      # the uuid takes two of them, then ri_lifetime_max_phys_footprint is the 29th


class Peak:
    def __enter__(self):
        self.most, self.stop = footprint(), threading.Event()
        def watch():
            while not self.stop.wait(.005):
                self.most = max(self.most, footprint())
        self.thread = threading.Thread(target=watch, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join()


def give_back(core, torch):
    """What a layer's merging leaves in Metal's cache is given back after each layer, where the source does not do it itself."""
    prepare = core.prepare

    def each(model, layer=None):
        def one_layer(*args):
            layer(*args)
            torch.mps.empty_cache()
        return prepare(model, one_layer) if layer else prepare(model)
    core.prepare = each


def one(folder, way, device):
    import torch
    import transformers
    from freevideo_engine.prompt_vlm import core
    from freevideo_engine.prompt_vlm import load
    resident, helped = load.resident, way != 'whole' and device == 'mps' and 'mps.empty_cache' not in Path(load.__file__).read_text(encoding='utf-8')
    if helped:
        give_back(core, torch)
    result = dict(way=way, start=footprint(), helped=helped)
    with Peak() as peak:
        began = time.monotonic()
        if way == 'whole':
            model = transformers.Qwen3VLForConditionalGeneration.from_pretrained(folder, dtype=torch.bfloat16, device_map='cpu',
                local_files_only=True, trust_remote_code=False, attn_implementation='sdpa').eval()
            core.prepare(model)
            model = model.to(device)
        else:
            model = resident(folder, torch, device, 'int8' if way == 'int8' else 'bf16', skip_vision=way == 'no-pictures')
            if device == 'mps':
                torch.mps.empty_cache()
        core.use_expanded_kv_heads()
        result.update(load_seconds=round(time.monotonic() - began, 2), loading=peak.most)
        gc.collect()
        result['held'] = footprint()
        ids = torch.randint(0, 150000, (1, 600), generator=torch.Generator().manual_seed(3)).to(device)
        marks, cache, times, peak.most = [], None, [], footprint()
        with torch.inference_mode():
            for _ in range(24):
                began = time.monotonic()
                out = model(input_ids=ids, past_key_values=cache, use_cache=True, logits_to_keep=1)
                cache, last = out.past_key_values, out.logits[:, -1].float().cpu()
                times.append(time.monotonic() - began)
                marks.append(hashlib.sha256(last.numpy().tobytes()).hexdigest()[:16])
                ids = last.argmax(-1, keepdim=True).to(device)
        result.update(running=peak.most, peak=max(peak.most, result['loading'], highest() or 0), kernel=highest(),
                      first_seconds=round(times[0], 2), token_seconds=round(sorted(times[1:])[11], 4), marks=marks, finite=bool(torch.isfinite(last).all()))
    print('RESULT ' + json.dumps(result), flush=True)


def main():
    work, device = Path(sys.argv[1]), sys.argv[sys.argv.index('--device') + 1] if '--device' in sys.argv else 'mps'
    if '--one' in sys.argv:
        at = sys.argv.index('--one')
        return one(Path(sys.argv[at + 1]), sys.argv[at + 2], device)
    import torch
    if device == 'mps':
        try:
            (torch.ones(8, device='mps') * 2).sum().item()
            print('metal', torch.mps.recommended_max_memory() / 2**30, 'GiB recommended', flush=True)
        except Exception as error:  # noqa: BLE001 - no Metal here is an answer of its own
            print('VERDICT CANNOT TELL: no Metal on this computer:', repr(error)[:200])
            return 3
    rows, bad = {}, []
    for layers in LAYERS:
        folder = work / f'm{layers}'
        size = build(folder, layers)
        for way in ('whole', 'layers', 'no-pictures', 'int8'):
            done = subprocess.run([sys.executable, '-B', __file__, str(work), '--device', device, '--one', str(folder), way], capture_output=True, text=True)
            found = [line[7:] for line in done.stdout.splitlines() if line.startswith('RESULT ')]
            if not found:
                bad.append(f'{layers} layers, {way}: ended with {done.returncode}: {done.stderr[-600:]}')
                print('BAD', bad[-1], flush=True)
                continue
            row = rows[layers, way] = json.loads(found[0])
            print(f'{layers} layers ({size / 2**30:.2f} GiB) {way:12} start {row["start"] / 2**30:.2f} loading {row["loading"] / 2**30:.2f} held {row["held"] / 2**30:.2f} '
                  f'running {row["running"] / 2**30:.2f} peak {row["peak"] / 2**30:.2f} (kernel {(row["kernel"] or 0) / 2**30:.2f}) GiB, load {row["load_seconds"]} s, first {row["first_seconds"]} s, a word {1000 * row["token_seconds"]:.0f} ms, {row["marks"][0]} {row["marks"][-1]}{" (cache given back by this check)" if row["helped"] else ""}', flush=True)
        if (layers, 'whole') in rows:
            for way in ('layers', 'no-pictures'):
                if (layers, way) in rows and rows[layers, way]['marks'] != rows[layers, 'whole']['marks']:
                    bad.append(f'{layers} layers: {way} says something else than whole')
    for way in ('whole', 'layers', 'no-pictures', 'int8'):
        if all((n, way) in rows for n in LAYERS):
            a, b = (rows[n, way]['peak'] / 2**30 for n in LAYERS)
            each = (b - a) / (LAYERS[1] - LAYERS[0])
            print(f'{way:12} {each:.3f} GiB a layer; worked out for {REAL} layers: {a + each * (REAL - LAYERS[0]):.2f} GiB, '
                  f'a word {1000 * (rows[LAYERS[0], way]["token_seconds"] + (rows[LAYERS[1], way]["token_seconds"] - rows[LAYERS[0], way]["token_seconds"]) / (LAYERS[1] - LAYERS[0]) * (REAL - LAYERS[0])):.0f} ms (not measured)')
    for line in bad:
        print('  BAD', line)
    print('VERDICT', 'FAIL' if bad else 'PASS')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())

"""Removing an area from a video starts from keyframes with the area already taken out by the image model.

The image model (Qwen-Image, the image side's own area edit) removes what is in the selection on a few frames
spread over the part; region_video.prefill carries those clean frames into every frame's selection, and the
video model then finishes the selection from there with the part's own motion and light.
"""
import gc

import numpy as np

# The image side's area edit is prompt driven; a removal has no prompt of its own.
REMOVE_PROMPT = 'Remove what is in the selection'
# Pixels the selection is grown by for the image model, so the thing's edge and contact shadow go too.
GROW = 8
NEEDS_IMAGE_MODEL = 'Removing an area needs the image model; install it first'


def image_model_ready(root=None):
    from .image_gen import image_pack
    try:
        return bool(image_pack.ready(root))
    except Exception:
        return False


def _grown(mask, grow):
    from scipy.ndimage import binary_dilation
    hole = np.asarray(mask, dtype=np.uint8) >= 128
    if grow:
        hole = binary_dilation(hole, np.ones((2 * grow + 1, 2 * grow + 1), dtype=bool))
    return hole


# Room the keyframe process needs beside the weights it would copy: pictures, activations, the encoder's output.
WORKING_BYTES = 3 << 30


def clean_keyframes(pictures, masks, indices, *, root=None, device='cuda', gpu_budget_bytes=None, seed=0,
                    progress=None, ram_budget_bytes=None):
    """{index: picture (H, W, 3) uint8} for each keyframe index, with that frame's selection removed.

    The image model is loaded here and released before returning, so the video model loads into a free card."""
    from PIL import Image
    from .image_gen import image_pack
    if not image_model_ready(root):
        raise RuntimeError(NEEDS_IMAGE_MODEL)
    from .image_gen.image_runner import ImageRunner
    height, width = pictures.shape[1:3]
    folder = image_pack.base(root)
    mapped = None
    if ram_budget_bytes:
        # Within the video request's RAM budget: weights it cannot copy are read through file mappings instead.
        weights = sum(path.stat().st_size for path in folder.rglob('*.safetensors'))
        mapped = weights + WORKING_BYTES > ram_budget_bytes or None
    runner = ImageRunner(folder, device=device, gpu_budget_bytes=gpu_budget_bytes, mapped=mapped)
    clean = {}
    try:
        for done, index in enumerate(indices):
            hole = _grown(masks[min(index, len(masks) - 1)], GROW)
            if not hole.any():
                clean[index] = pictures[index]
                continue
            picture = Image.fromarray(np.ascontiguousarray(pictures[index]))
            mask = Image.fromarray(hole.astype(np.uint8) * 255, mode='L')
            result = runner.generate(REMOVE_PROMPT, width=width, height=height, seed=seed,
                                     reference_images=[picture], edit_mask=mask)
            result = np.asarray(result.convert('RGB'), dtype=np.uint8)
            if result.shape != pictures[index].shape:
                raise ValueError('The image model returned a picture of another size')
            clean[index] = result
            if progress is not None:
                progress(done + 1, len(indices))
    finally:
        close = getattr(runner, 'close', None)
        if callable(close):
            close()
        del runner
        gc.collect()
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except ImportError:
            pass
    return clean


def _save(path, clean, seconds, peak_bytes=0):
    arrays = {'k%d' % index: picture for index, picture in clean.items()}
    with open(path, 'wb') as handle:
        np.savez(handle, seconds=np.float64(seconds), peak_bytes=np.int64(peak_bytes), **arrays)


def load(path, shape):
    """({index: picture}, dict(seconds, peak_gpu_bytes) of the image model) from run_process's file, checked against
    the part's shape."""
    with np.load(path, allow_pickle=False) as data:
        clean = {int(name[1:]): data[name] for name in data.files if name.startswith('k')}
        seconds = dict(seconds=round(float(data['seconds']), 1),
                       peak_gpu_bytes=int(data['peak_bytes']) if 'peak_bytes' in data.files else None)
    if not clean or any(picture.shape != tuple(shape[1:]) or picture.dtype != np.uint8 for picture in clean.values()):
        raise ValueError('The cleaned keyframes do not match the part')
    return clean, seconds


def run_process(request_path, request, destination, env):
    """Clean the keyframes of the request's part in a process of its own; returns the file the worker reads."""
    import subprocess
    import sys
    from pathlib import Path
    destination = Path(destination)
    out = destination.with_suffix('.keyframes.npz')
    log = destination.with_suffix('.keyframes.log')
    if out.is_file():
        return out          # a retry of the same run: cleaned already
    with open(log, 'wb') as handle:
        code = subprocess.call([sys.executable, '-m', 'freevideo_engine.region_clean', '--request', str(request_path),
                                '--out', str(out)], env=env, stdout=handle, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL)
    if code != 0 or not out.is_file():
        try:
            lines = log.read_text(encoding='utf-8', errors='replace').strip().splitlines()
        except OSError:
            lines = []
        if any(NEEDS_IMAGE_MODEL in line for line in lines[-3:]):
            raise ValueError(NEEDS_IMAGE_MODEL)
        # The exception line, not a library warning printed before it; a process killed from outside has none.
        errors = [line for line in lines if 'Error' in line.split(':', 1)[0]]
        reason = errors[-1] if errors else ('stopped by signal %d' % -code if code < 0 else 'exit code %d' % code)
        raise RuntimeError('The image model could not clean the keyframes: ' + reason)
    return out


def main(argv=None):
    import argparse
    import json
    import time
    from . import region_video
    parser = argparse.ArgumentParser(description='Clean the keyframes of a Remove area request with the image model.')
    parser.add_argument('--request', required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args(argv)
    with open(args.request, encoding='utf-8') as handle:
        request = json.load(handle)
    region = region_video.parse(request['region_edit'])
    geometry = request['geometry']
    pictures = region_video.read(region, geometry)['pictures']
    from .image_gen.segment import point_tracker
    masks = region_video.frame_masks(region, pictures.shape[0], (geometry['width'], geometry['height']),
                                     pictures=pictures, tracker=point_tracker())
    # The thing with its shadow and reflection, as a box, less what the user cut out.
    masks = region_video.removal_masks(masks, region_video.kept_area(region, (geometry['width'], geometry['height'])))
    limit = request.get('allocator_limit_bytes')
    try:
        import torch
        if torch.cuda.is_available():
            if limit:
                # The same allocator cap the video worker runs under (a benchmark of a smaller card).
                from . import room
                total = torch.cuda.get_device_properties(0).total_memory
                room.allow(min(limit, total), total, torch=torch)
            torch.cuda.reset_peak_memory_stats()
    except ImportError:
        torch = None
    started = time.monotonic()
    clean = clean_keyframes(pictures, masks, region_video.keyframes(pictures.shape[0]),
                            gpu_budget_bytes=request.get('gpu_budget_bytes'), seed=int(request.get('seed') or 0) % 2**63,
                            ram_budget_bytes=request.get('region_ram_budget_bytes'))
    partial = args.out + '.partial'
    peak = torch.cuda.max_memory_allocated() if torch is not None and torch.cuda.is_available() else 0
    _save(partial, clean, time.monotonic() - started, peak)
    import os
    os.replace(partial, args.out)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

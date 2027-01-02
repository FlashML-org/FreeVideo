"""Run isolated music inference and emit a final machine-readable JSON line."""
import argparse
import json
from pathlib import Path
import sys
import time

from .pipeline import MODES, BadRequest, load, validate_request, write_wav

# Free VRAM at start -> mode. XL DiT + LM + text + VAE resident need about
# 16 GiB; one BF16 DiT stage about STAGED; the int8 DiT stage about INT8.
# Below that, DiT blocks stream from the files (slow, same samples as staged).
RESIDENT_FROM_GIB = 20.
STAGED_FROM_GIB = 10.5
INT8_FROM_GIB = 6.5


def choose_mode(free_gib):
    if free_gib >= RESIDENT_FROM_GIB:
        return "resident"
    if free_gib >= STAGED_FROM_GIB:
        return "staged"
    return "int8" if free_gib >= INT8_FROM_GIB else "stream"


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise BadRequest(message)


MOST_SAID = 1 << 16


def _said(line):
    try:
        caption = json.loads(line)
    except ValueError:
        caption = None
    if not isinstance(caption, str):
        raise BadRequest("the caption is missing")
    return caption


def main(argv=None):
    phase = "request"
    try:
        parser = _Parser(description=__doc__)
        parser.add_argument("--root", required=True)
        parser.add_argument("--out", required=True)
        # Left out, the caption comes as one JSON line on standard input: a command line is there for every program to read.
        parser.add_argument("--caption")
        parser.add_argument("--seconds", required=True, type=float)
        parser.add_argument("--seed", required=True, type=int)
        parser.add_argument("--mode", choices=("auto",) + MODES, default="auto")
        parser.add_argument("--device", default="cuda")
        # With --frames the piece is cut to the timeline, levelled under the video sound and faded (mix.finish).
        parser.add_argument("--frames", type=int)
        parser.add_argument("--fps", type=float, default=24.)
        parser.add_argument("--quiet", default="[]")
        # Things the music should leave out, a JSON list of English names ("drums").
        parser.add_argument("--avoid", default="[]")
        args = parser.parse_args(argv)
        if args.caption is None:
            args.caption = _said(sys.stdin.buffer.readline(MOST_SAID))
        validate_request(args.caption, args.seconds, args.seed)
        quiet = _quiet(args.quiet)
        avoid = _avoid(args.avoid)
        if args.frames is not None and not (0 < args.frames and 0 < args.fps):
            raise BadRequest("frames and fps must be positive")
        import torch
        cuda = args.device == "cuda" and torch.cuda.is_available()
        mode, device = args.mode, args.device if cuda else "cpu"
        from .. import room
        from ..card_again import KEEP, again
        with room.limited(device, keep=KEEP), room.pace.guard(device=device):
            if cuda:
                torch.cuda.reset_peak_memory_stats()
                if mode == "auto":
                    # On Windows this process's part of the card, not what a browser leaves of it: another mode is another sound.
                    free = room.share(device, keep=0)
                    mode = choose_mode((room.left(device) if free is None else free) / 2**30)
            elif mode == "auto":
                mode = "resident"
            start = time.perf_counter()
            phase = "load"
            pipeline = load(args.root, device=args.device, mode=mode)
            _synchronize(torch, cuda)
            load_s = time.perf_counter() - start
            start = time.perf_counter()
            phase = "generate"

            def compose():
                return pipeline.generate(args.caption, args.seconds, args.seed, **(dict(avoid=avoid) if avoid else {}))
            # Where a larger way finds the card full, music_service starts again with this one, which needs the least.
            audio = again(compose, device) if mode == "stream" else compose()
            _synchronize(torch, cuda)
            generate_s = time.perf_counter() - start
        if args.frames is not None:
            from .mix import finish
            audio = finish(audio.numpy(), args.frames, args.fps, quiet)
        path = Path(args.out).resolve()
        phase = "write"
        if path.suffix.lower() == ".mp4":
            from .mix import write_mp4
            write_mp4(path, audio)
        else:
            write_wav(path, audio)
        result = dict(ok=True, path=str(path), seconds=audio.shape[1] / 48000,
                      sample_rate=48000, load_s=load_s, generate_s=generate_s, mode=mode,
                      sequential=mode != "resident",
                      lm_s=getattr(pipeline, "stage_times", {}).get("lm_s", 0.0),
                      peak_vram_gib=torch.cuda.max_memory_allocated() / 2**30 if cuda else None)
        code = 0
    except Exception as exc:
        import torch
        if isinstance(exc, BadRequest):
            error = "bad_request"
        elif isinstance(exc, FileNotFoundError) and phase == "load":
            error = "model_missing"
        elif _card_memory(exc):
            error = "out_of_memory"
        elif isinstance(exc, OSError) and phase == "write":
            error = "write_failed"
        else:
            error = "inference_failed"
        from ..failure_details import error_name
        result = dict(ok=False, error=error, exception=error_name(exc), detail=str(exc)[:2000], mode=locals().get("mode"))
        code = 1
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return code


# A card short of memory, as CUDA, cuBLAS and cuDNN say it outside torch's own OutOfMemoryError (Windows drivers).
_MEMORY_WORDS = ("out of memory", "CUBLAS_STATUS_ALLOC_FAILED", "CUDNN_STATUS_ALLOC_FAILED", "CUDNN_STATUS_NOT_ENOUGH_WORKSPACE")


def _card_memory(exc):
    from ..card_again import full
    text = str(exc)
    return full(exc) or isinstance(exc, RuntimeError) and any(word in text for word in _MEMORY_WORDS)


def _quiet(text):
    try:
        spans = json.loads(text)
        return [(int(start), int(frames)) for start, frames in spans]
    except (TypeError, ValueError) as error:
        raise BadRequest("quiet must be a JSON list of [start, frames]") from error


def _avoid(text):
    try:
        names = json.loads(text)
    except ValueError as error:
        raise BadRequest("avoid must be a JSON list of names") from error
    if (not isinstance(names, list) or len(names) > 32
            or not all(isinstance(name, str) and 0 < len(name) <= 40 and name.isprintable() for name in names)):
        raise BadRequest("avoid must be a JSON list of names")
    return names


def _synchronize(torch, cuda):
    if cuda:
        torch.cuda.synchronize()


if __name__ == "__main__":
    sys.exit(main())

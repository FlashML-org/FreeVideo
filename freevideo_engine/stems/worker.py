"""Run one audio separation in an isolated process and emit a final machine-readable JSON line."""
import argparse
import json
import os
from pathlib import Path
import sys

PROGRESS = 'progress'


def told(out):
    """Say how far the separation is in <out>/progress, whole each time: the service ends a worker that goes no further."""
    def tell(fraction):
        path = Path(out) / PROGRESS
        try:
            path.with_suffix('.new').write_text('%.4f' % fraction, encoding='ascii')
            os.replace(path.with_suffix('.new'), path)
        except OSError:     # read at this moment (Windows), or a full disk: the next part says it again
            pass
    return tell


def main(argv=None):
    code = 'bad_request'
    try:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument('--weights', required=True)
        parser.add_argument('--source', required=True)
        parser.add_argument('--out', required=True)
        parser.add_argument('--device', default='cuda')
        parser.add_argument('--limit-bytes', type=int)
        parser.add_argument('--processor', action='store_true')
        args = parser.parse_args(argv)
        from .separate import separate_file
        code = 'separation_failed'
        paths, numbers = separate_file(args.source, args.out, args.weights, device=args.device, limit_bytes=args.limit_bytes,
                                       processor=args.processor, progress=told(args.out))
        result = dict(ok=True, paths={name: str(Path(path)) for name, path in paths.items()}, **numbers)
        status = 0
    except Exception as exc:
        try:
            from .separate import card_full
            if card_full(exc):
                code = 'out_of_memory'
        except ImportError:
            pass
        if isinstance(exc, MemoryError):
            code = 'out_of_memory'
        if isinstance(exc, FileNotFoundError):
            code = 'model_missing'
        elif type(exc).__name__ == 'SeparationError' and exc.args:
            code = str(exc.args[0])
        from ..failure_details import error_name
        result = dict(ok=False, error=code, exception=error_name(exc), detail=str(exc)[:2000])
        status = 1
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return status


if __name__ == '__main__':
    sys.exit(main())

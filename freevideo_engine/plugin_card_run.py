"""One function of a plugin with the graphics card, in a process that ends with it (context.on_card).

    python -m freevideo_engine.plugin_card_run --plugin <id> --call <folder> --out <folder>

The queue (plugin_video_desk) starts it while it holds the card, and lets go once this process and all it started are gone. `ask` in the
folder is what plugin_video_pipe.Remote.on_card wrote, `answer` what it reads: both by the plugin's own processes, never by the queue.
There is no way from here to the video model, which waits for the card this process has.
"""
import argparse
import os
import pickle
import sys
import traceback
from pathlib import Path


def main(argv=None):
    parser = argparse.ArgumentParser(prog='freevideo_engine.plugin_card_run')
    parser.add_argument('--plugin', required=True)
    parser.add_argument('--call', required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args(argv)
    from . import plugin_host as host
    from .plugin_environment import ends_first
    ends_first()
    folder = host.folder_of(args.plugin)
    call = Path(args.call)
    os.environ['FREEVIDEO_PLUGIN_PROGRESS'] = str(Path(args.out) / 'progress.json')
    try:
        host._import(host.read_manifest(folder), folder)
        function, given, named = pickle.loads((call / 'ask').read_bytes())
        answer = True, function(*given, **named)
        packed = pickle.dumps(answer)
    except Exception as error:   # noqa: BLE001 - the plugin's own, raised again in its run
        traceback.print_exception(error)
        packed = _packed(error)
    temporary = call / 'answer.part'
    temporary.write_bytes(packed)
    os.replace(temporary, call / 'answer')
    return 0


def _packed(error):
    """The error as its run can read it: itself where that works there, else its words. One of the graphics part is known by its words
    (plugin_node_run.memory_short), and its class may need the card's libraries to be read."""
    if type(error).__module__ in ('builtins', 'freevideo_engine.plugin_video_pipe'):
        try:
            packed = pickle.dumps((False, error))
            pickle.loads(packed)
            return packed
        except Exception:   # noqa: BLE001
            pass
    return pickle.dumps((False, RuntimeError('%s: %s' % (type(error).__name__, error))))


if __name__ == '__main__':
    sys.exit(main())

"""Opens a part of a video as the numbers the video model draws on: its signal, and the noise a seed gives (video_state.opened).

A process of its own encodes it, in its turn among the videos (plugin_video_engine): the model that encodes is small, so the
video model stays loaded beside it where there is room for both, and is let go only where there is not.
"""
import json
import logging
import os
import subprocess
import tempfile
import time
from pathlib import Path

LABEL = 'Reading the video'
NEEDED_GPU_BYTES = 8 << 30
SECONDS = .1


def run(borrowed, host):
    """generation.run for such a request. `borrowed`: {'open': {clip, first, count, seed, width, height, into}}."""
    from . import comfy_bridge, processes
    from .generation import InterruptProcessingException
    from .resident_process import OWNER
    asked = borrowed['open']
    host.make_room(None)
    host.publish(dict(label=LABEL, phase='load', new_request=True))
    source = Path(comfy_bridge.source_root()).resolve()
    root, machine = comfy_bridge.installation(source)
    environment = comfy_bridge.engine_environment(root, source)
    environment.update(FREEVIDEO_HOME=str(root), PYTHONPATH=str(source), PYTHONUNBUFFERED='1', PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    for key in ('FREEVIDEO_RUNTIME_LOCK_FD', 'FREEVIDEO_RUNTIME_LOCK_HANDLE'):
        environment.pop(key, None)
    target = Path(asked['into'])
    with tempfile.TemporaryDirectory(prefix='.open-', dir=target.parent) as directory:
        work = Path(directory)
        (work / 'request.json').write_text(json.dumps(dict(asked, lock=str(root / 'engine.lock'), machine=machine)), encoding='utf-8')
        command = processes.module_command('freevideo_engine.video_open', '--work', work)
        command[0] = str(machine['python'])
        with (work / 'worker.log').open('wb') as log:
            child = processes.popen(command, env=environment, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True, supervise=True, pass_fds=processes.descriptors())
            released = False
            try:
                while child.poll() is None:
                    if host.cancel_requested():
                        raise InterruptProcessingException('Cancelled')
                    if not released and (work / 'waiting').is_file():
                        host.hand_over()
                        OWNER.release('video_open')
                        (work / 'ready').touch()
                        released = True
                    try:
                        child.wait(timeout=SECONDS)
                    except subprocess.TimeoutExpired:
                        pass
            except BaseException:
                processes.stop(child)
                raise
        try:
            answer = json.loads((work / 'answer.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            answer = {}
        if child.returncode or 'grid' not in answer:
            said = answer.get('error') or 'The process that reads the video ended with code %s' % child.returncode
            logging.warning('[FreeVideo] A part of a video could not be opened: %s', said)
            raise RuntimeError(said)
    host.publish(dict(label=LABEL, phase='complete', overall=dict(status='complete', fraction=1.)))
    return dict(output=target, summary=dict(grid=answer['grid']), reused=False)


def _room(work, torch):
    """Waits until the encoder has room on the card, asking once for it."""
    if torch.cuda.mem_get_info()[0] >= NEEDED_GPU_BYTES:
        return
    (work / 'waiting').touch()
    while not (work / 'ready').is_file():
        time.sleep(.05)


def main():
    import argparse
    from .monitoring import save
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work', required=True, type=Path)
    work = parser.parse_args().work
    asked = json.loads((work / 'request.json').read_text(encoding='utf-8'))
    machine = asked['machine']
    try:
        # As managed starts the engine: this installation's card, model and model code, set before torch reads them.
        from .testing import environment
        os.environ.update(environment(machine))
        import torch
        from . import processes, video_state
        from .paths import add_vdn
        add_vdn()
        from .frame_upscale import _lock
        with processes.worker_signals():
            _room(work, torch)
            with _lock(asked['lock'], lambda: None):
                grid = video_state.opened(dict(clip=asked['clip'], first=asked['first'], count=asked['count']),
                                          dict(width=asked['width'], height=asked['height']), machine['base'], asked['seed'], asked['into'])
        save(work / 'answer.json', dict(grid=grid))
    except Exception as error:
        from .adaptive import classify_failure
        kind = (classify_failure(error) or {}).get('kind')
        save(work / 'answer.json', dict(error=type(error).__name__ + ': ' + str(error), kind=kind))
        import traceback
        traceback.print_exc()
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

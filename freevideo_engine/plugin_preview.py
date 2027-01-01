"""A plugin node's picture with other settings, drawn while a person moves a slider on its card.

A node offers it with a `preview` function (interface 2) that takes arrays and gives one back. `picture` answers one
request of the page: the card's large picture with the values as they are now, and whether it came fast enough to follow the
slider (`live`; else the page asks when the slider is let go). None: there is none now; nothing is told and nothing counts
against the plugin.

Drawn by one process at a time (plugin_preview_run), started when a card is selected (`warm`) or its settings first ask, and
ended with the box: after a minute without a request, when another box opens, when the plugin is turned off, updated or
removed, and when a request takes too long or too much memory or the computer runs short of it. It never waits for or takes
the graphics card, and downloads nothing.
"""
import argparse
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import plugin_edit, plugin_english, plugin_environment, plugin_host as host

SIDE_MOST = 960
BOX = re.compile(r'[A-Za-z0-9_-]{1,64}')
START_SECONDS, DRAW_SECONDS, IDLE_SECONDS = 20, 3, 60
MEMORY = 2 * 1024 ** 3      # it may take this much more than after its start, never more than leaves LEAST_LEFT free
LEAST_LEFT = 1024 ** 3      # with less memory free on the computer it is not started, and makes room at once
SAID = 4000                 # of what the plugin printed, the last bytes, for the log
FAILURES = 2                # a box whose process had to be ended this often gets no more pictures
FAMILY_SECONDS = 2          # between two looks at which processes it has: each reads the computer's whole list
LIVE_SECONDS = .12          # one drawn within this follows the slider
THREADS = ('OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'NUMEXPR_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'OPENCV_FOR_THREADS_NUM')
HIDDEN = ('CUDA_VISIBLE_DEVICES', 'HIP_VISIBLE_DEVICES', 'ROCR_VISIBLE_DEVICES')
log = logging.getLogger(__name__)


class _Child:
    """One drawing process of one plugin's node."""

    def __init__(self, plugin_id, node, loaded, python, folder):
        self.plugin, self.node, self.loaded = plugin_id, node, loaded
        self.why = None                 # why it was ended: closed, room, late, memory, garbled
        self.used, self.base = time.monotonic(), None
        self.family, self.counted = [], None      # its processes, and when they were last looked for
        self.deadline = self.used + START_SECONDS
        environment = plugin_environment.for_plugin(folder, **dict.fromkeys(THREADS, '2'), **dict.fromkeys(HIDDEN, '-1'), PYTHONIOENCODING='utf-8')
        flags = 0x08000000 | 0x00004000 if os.name == 'nt' else 0      # CREATE_NO_WINDOW, BELOW_NORMAL_PRIORITY_CLASS
        self.said = b''
        self.process = subprocess.Popen([python, '-m', 'freevideo_engine.plugin_preview_run', '--plugin', plugin_id, '--node', node], cwd=str(folder),
                                        env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)
        self.listener = threading.Thread(target=self._listen, daemon=True, name='plugin-preview-said')
        self.listener.start()
        threading.Thread(target=self._watch, daemon=True, name='plugin-preview').start()

    def start(self):
        """None once it is ready, else what went wrong."""
        head, _ = self._answer()
        self.deadline = None
        if head and head.get('ready'):
            self.base = self._memory()
            return None
        return (head or {}).get('error') or 'ended'

    def ask(self, message):
        """(WebP or None, what went wrong or None, the seconds the drawing took)"""
        self.used, self.deadline = time.monotonic(), time.monotonic() + DRAW_SECONDS
        try:
            self.process.stdin.write(json.dumps(message).encode('utf-8') + b'\n')
            self.process.stdin.flush()
            head, body = self._answer()
        except OSError:
            head, body = None, None
        if head is None:      # it has ended, or answers in a way nobody understands: its end is known at once, not a moment later
            try:
                self.process.wait(1)
            except subprocess.TimeoutExpired:
                self.end('late')
        elif body and not (body[:4] == b'RIFF' and body[8:12] == b'WEBP'):      # the plugin wrote into the answers
            body = None
            self.end('garbled')
        self.used, self.deadline = time.monotonic(), None
        seconds = (head or {}).get('seconds')
        return (body, None, seconds if type(seconds) in (int, float) else DRAW_SECONDS) if body \
            else (None, (head or {}).get('error') or self.why or 'ended', None)

    def _answer(self):
        try:
            head = json.loads(self.process.stdout.readline(65536))
            count = head.get('bytes', 0)
            body = self.process.stdout.read(count) if 0 < count <= 32 * 1024 ** 2 else b''
            return (head, body) if len(body) == count else (None, None)
        except (OSError, ValueError, AttributeError, TypeError):
            return None, None

    def alive(self):
        return self.why is None and self.process.poll() is None

    def end(self, why='closed'):
        if self.why is None:
            self.why = why
        self.process.kill()

    def _memory(self):
        """Bytes in use by it and all it started: on Windows the python.exe of an environment only starts the real one and waits."""
        try:
            import psutil
            if self.counted is None or time.monotonic() - self.counted > FAMILY_SECONDS:
                first = psutil.Process(self.process.pid)
                self.family, self.counted = [first, *first.children(recursive=True)], time.monotonic()
            used = 0
            for process in self.family:
                try:
                    used += process.memory_info().rss
                except psutil.Error:      # it has ended
                    pass
            return used or None
        except Exception:   # noqa: BLE001 - it has ended, or this system does not say
            return None

    def _listen(self):
        """Reads all it prints, so that it never waits for a reader, and keeps the end: a plugin may print without stopping."""
        while True:
            try:
                more = os.read(self.process.stderr.fileno(), 65536)
            except (OSError, ValueError):
                return
            if not more:
                return
            self.said = (self.said + more)[-SAID:]

    def _watch(self):
        from . import system
        looked = 0.
        while self.process.poll() is None:
            now, deadline = time.monotonic(), self.deadline
            if deadline is not None and now > deadline:
                self.end('late')
            elif now - self.used > IDLE_SECONDS or host._loaded.get(self.plugin) is not self.loaded:
                self.end()
            elif self.base is not None and (self._memory() or 0) > self.base + MEMORY:
                self.end('memory')
            elif self.base is not None and now - looked > .5:
                looked = now
                if (system.system_memory().get('available_bytes') or MEMORY) < LEAST_LEFT:
                    self.end('room')
            time.sleep(.1)
        self.process.wait()
        self.listener.join(1)
        self.process.stderr.close()
        self._tell()

    def _tell(self):
        text = self.said.decode('utf-8', 'replace').strip()
        if text or self.why in ('late', 'memory'):
            log.info('the previews of %s.%s ended (%s): %s', self.plugin, self.node, self.why or self.process.returncode, text)


class Previews:
    """The box that is open and its process. A newer request takes the place of the one that waits."""

    def __init__(self, python=None):
        self.python = python
        self.turn = threading.Condition()
        self.box, self.child, self.busy, self.serial = None, None, None, 0
        self.waiting = None     # the serial of the one request that waits for its turn
        self.failed = {}        # {box: how often its process had to be ended}
        self.error = None       # of the last request, for `measure`

    def picture(self, plugin_id, node_name, body):
        """(the WebP, whether it follows a slider), or None (also for {box, warm: true}, which only starts the process).
        LookupError: no such node, or it draws none. ValueError: not a request this understands."""
        loaded = host._loaded.get(plugin_id)
        node = loaded.api.nodes.get(node_name) if loaded is not None else None
        if node is None or node.get('preview') is None:
            raise LookupError(node_name)
        box = body.get('box')
        if not isinstance(box, str) or not BOX.fullmatch(box):
            raise ValueError('box')
        message = None if body.get('warm') is True else _message(plugin_id, node, body)
        with self.turn:
            if box != self.box:
                self._close()
                self.box = box
            if message is None and (self.waiting or self.busy == box):
                return None      # a picture of this box is on its way: the process starts for that
            self.serial += 1
            mine = self.waiting = self.serial
            self.turn.notify_all()
            while self.busy and self.waiting == mine:
                self.turn.wait()
            if self.waiting != mine:      # a newer request, or the box was closed
                return None
            self.waiting, self.busy = None, box
        try:
            return self._drawn(box, plugin_id, node_name, loaded, message)
        finally:
            with self.turn:
                self.busy = None
                self.turn.notify_all()

    def _drawn(self, box, plugin_id, node_name, loaded, message):
        if self.failed.get(box, 0) >= FAILURES:
            return None
        child = self.child
        if child is None or not child.alive() or (child.plugin, child.node) != (plugin_id, node_name) or child.loaded is not loaded:
            if child is not None:
                child.end()
            from .system import system_memory
            if (system_memory().get('available_bytes') or MEMORY) < LEAST_LEFT:
                return None
            from .plugin_node_queue import QUEUE
            python, folder = QUEUE._interpreter()
            child = _Child(plugin_id, node_name, loaded, self.python or python, folder)
            with self.turn:
                if self.box != box:      # closed while it was started
                    child.end()
                    return None
                self.child = child
            self.error = child.start()
            if self.error:
                child.end('late' if child.why is None else child.why)
                if child.why not in ('closed', 'room'):
                    self._count(box, FAILURES)      # it would not start the next time either
                return None
        if message is None:      # only to have it ready
            return None
        picture, self.error, seconds = child.ask(message)
        if picture is None and not child.alive() and child.why not in ('closed', 'room'):
            self._count(box, 1)
        return None if picture is None else (picture, seconds <= LIVE_SECONDS)

    def _count(self, box, by):
        self.failed[box] = self.failed.get(box, 0) + by
        while len(self.failed) > 50:
            self.failed.pop(next(iter(self.failed)))

    def _close(self):
        self.waiting = None
        self.box = None
        if self.child is not None:
            self.child.end()
            self.child = None

    def close(self, box=None):
        """The settings box was closed (`box` None: whichever is open)."""
        with self.turn:
            if box is None or box == self.box:
                self._close()
                self.turn.notify_all()


PREVIEWS = Previews()


def _stand_in(plugin_id, node):
    """What is drawn on while nothing is linked: the node's example picture, or a frame of FreeVideo's own clip."""
    from .plugin_try import CLIP
    found = host.node_example(plugin_id, node['name'])
    return str(found or CLIP) if found or CLIP.is_file() else None


def _message(plugin_id, node, body):
    """One request for the process, from the page's; every reference is looked up here as for a run."""
    from .plugin_node_queue import _resolve, _resolve_input
    inputs, values = body.get('inputs') or {}, body.get('values') or {}
    width, height, at = body.get('width'), body.get('height'), body.get('at') or 0
    if not isinstance(inputs, dict) or not isinstance(values, dict) or not all(type(side) is int and 16 <= side <= SIDE_MOST for side in (width, height)) \
            or type(at) not in (int, float) or not 0 <= at < 1e6:
        raise ValueError('request')
    ports = {port['name']: port for port in node['inputs']}
    media, first = {}, next(name for name, port in ports.items() if port['type'] in ('image', 'video'))
    for name, port in ports.items():
        if port['type'] not in ('image', 'video', 'mask') or plugin_edit.painted(port):      # nothing is followed for a picture while a slider moves
            continue
        value, kind = inputs.get(name), dict(port, type='image' if port['type'] == 'mask' else port['type'])
        if port.get('many'):
            value = value if isinstance(value, list) else []
            if len(value) > port['many']['max']:
                raise ValueError(name)
            media[name] = [_resolve(kind, one) for one in value]
        else:
            media[name] = _resolve(kind, value) if value else None
        if not media[name] and port['type'] != 'mask' and (name == first or not port.get('optional') and (port.get('many') or {}).get('min') != 0):
            found = _stand_in(plugin_id, node)
            media[name] = found and [found] if port.get('many') else found
    if not media[first]:
        raise ValueError(first)
    settings = {}
    for name, port in ports.items():
        if port['type'] in host.VALUE_TYPES and port['type'] != 'file':
            settings[name] = host._value(port, values.get(name, port.get('default')))
            if port.get('english'):
                settings[name] = plugin_english.known(settings[name])     # nothing is asked for a preview
        elif port['type'] == 'file':      # one the person picked; None until then
            try:
                settings[name] = _resolve_input(values.get(name), port)
            except ValueError:
                settings[name] = None
        elif name not in media:
            settings[name] = None
    return dict(media=media, masks=[name for name in media if ports[name]['type'] == 'mask'], first=first, at=at, width=width, height=height,
                values={name: value for name, value in host.settled(node['inputs'], settings).items() if name not in media})


# For whoever makes a plugin (plugin_dev.check) -----------------------------------------------------------------------
def measure(folder):
    """[{node, seconds} or {node, error}] for every node of a plugin folder that draws previews, from a copy of it."""
    from . import plugin_dev
    rows = []
    with tempfile.TemporaryDirectory(prefix='fv-plugin-copy-', ignore_cleanup_errors=True) as directory:
        os.environ.update(FREEVIDEO_PLUGINS='1', FREEVIDEO_PLUGINS_DIR=directory, FREEVIDEO_PLUGIN_GITHUB='1')
        plugin_dev.staged(folder, directory)
        host.load_all()
        previews = Previews(python=sys.executable)
        try:
            for plugin_id, loaded in list(host._loaded.items()):
                if loaded.folder.parent != Path(directory).resolve() and loaded.folder.parent != Path(directory):
                    continue
                for name, node in loaded.api.nodes.items():
                    if not node.get('preview'):
                        continue
                    for attempt in range(2):    # once more before it is called too slow: the computer may have been busy
                        spent = []
                        for turn in range(4):       # the first one starts the process and reads the picture
                            began = time.monotonic()
                            found = previews.picture(plugin_id, name, dict(box='try-%d-%d' % (len(rows), attempt), width=SIDE_MOST, height=SIDE_MOST))
                            spent.append(time.monotonic() - began)
                            if found is None:
                                break
                        if found is not None or previews.error != 'late':
                            break
                    rows.append(dict(node=name, **(dict(error=previews.error or 'no picture') if found is None else dict(seconds=round(sorted(spent[1:])[1], 3)))))
        finally:
            previews.close()
            if previews.child is not None:
                previews.child.process.wait(10)
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(prog='freevideo_engine.plugin_preview')
    parser.add_argument('folder')
    print(json.dumps(measure(Path(parser.parse_args(argv).folder).expanduser().resolve())), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())

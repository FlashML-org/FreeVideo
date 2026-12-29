"""Restart in the launcher keeps the videos: the page service is ended by force, as Restart does it on each system, and what
was in line is there again. Real service, real queue, real files; only the making of a video is a stand-in."""
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.request import ProxyHandler, Request, build_opener

import freevideo_engine
from freevideo_engine import jobs_journal, kept_queue, processes

SOURCE = Path(freevideo_engine.__file__).resolve().parents[1]


def graph(text='a paper boat', **inputs):
    values = dict(text=text, width=768, height=448, seconds=4.0, seed=7, two_pass=True, base_steps=8, refine_steps=3,
                  force_regenerate=False, preview=False, refine_from='')
    values.update(inputs)
    return {'5': dict(class_type='FreeVideoGenerate', inputs=values, _meta=dict(title='FreeVideo · Video + Audio'))}


# The page service as the launcher starts it; only the making of a video is a stand-in, that ends when its file is there.
SERVICE = """import runpy, sys, time
from pathlib import Path
from freevideo_engine import comfy_bridge, generation, processes
base = Path(sys.argv[sys.argv.index('--base') + 1])
TICKS = "import sys, time\\nwhile True: open(sys.argv[1], 'w').write(str(time.time())); time.sleep(.1)"
def run(inputs, host):
    processes.popen([sys.executable, '-c', TICKS, str(base / 'engine-at-work')], start_new_session=True, supervise=True)       # as the engine's process
    with open(base / 'started.txt', 'a') as said:
        said.write(inputs['text'] + '\\n')
    while not (base / ('end-' + inputs['text'])).exists():
        host.interrupted()
        time.sleep(.02)
    relative = Path('FreeVideo/2026-11-18') / ('%032x' % sum(map(ord, inputs['text']))) / 'video.mp4'
    output = base / 'output' / relative
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(b'video')
    output.with_suffix('.request.json').write_text('{"success": true, "geometry": {"width": 768, "height": 448, "frames": 97, "seconds": 4.0, "fps": 24}}')
    return dict(output=output, report='{}', measured={}, summary=dict(video=relative.as_posix()), relative=relative,
                output_root=base / 'output', reused=False)
home = base / 'home'
home.mkdir(exist_ok=True)
comfy_bridge.installation = lambda *a, **k: (home, home)
generation.run, generation.validate_inputs = run, lambda *a, **k: True
runpy.run_module('freevideo_engine.page_service', run_name='__main__', alter_sys=True)
"""


@unittest.skipUnless(importlib.util.find_spec('aiohttp'), 'the page service needs aiohttp')
class RealServiceTests(unittest.TestCase):
    """The service is ended by force, as the launcher's Restart does it on each system, and started again."""
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)       # Windows may hold a file of an ended program a moment longer
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            self.url = 'http://127.0.0.1:%d' % probe.getsockname()[1]

    def ask(self, path, **value):
        request = Request(self.url + path, data=json.dumps(value).encode() if value else None, headers={'Content-Type': 'application/json'})
        with build_opener(ProxyHandler({})).open(request, timeout=5) as reply:
            return json.loads(reply.read() or b'null')

    def start(self):
        log = open(self.root / 'service.log', 'ab')
        self.addCleanup(log.close)
        service = processes.popen([sys.executable, '-B', '-c', SERVICE, '--base', str(self.root), '--port', self.url.rpartition(':')[2]],
                                  cwd=SOURCE, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                  env=dict(os.environ, FREEVIDEO_HOME=str(self.root / 'home'), CUDA_VISIBLE_DEVICES=''), start_new_session=True, supervise=True)
        self.addCleanup(self.end, service)
        def there():
            self.assertIsNone(service.poll(), (self.root / 'service.log').read_text('utf-8', 'replace')[-3000:])
            try:
                return self.ask('/queue')
            except OSError:
                return None
        self.until(there, 60)
        return service

    def end(self, service):
        """As stop_owned_server(again=True): and what it had started for the video is gone with it."""
        processes.stop(service, grace=0)
        beat = self.root / 'engine-at-work'
        if beat.exists():
            deadline, last = time.monotonic() + 10, None
            while (now := beat.read_text()) != last:
                self.assertLess(time.monotonic(), deadline, 'the process that made the video is still there')
                last = now
                time.sleep(.6)

    def until(self, check, seconds=20):
        began = time.monotonic()
        while not check():
            self.assertLess(time.monotonic(), began + seconds, (self.root / 'service.log').read_text('utf-8', 'replace')[-3000:])
            time.sleep(.05)
        print('waited %.1f s of the %d s it may take ...' % (time.monotonic() - began, seconds), end=' ', flush=True)

    def line(self):
        value = self.ask('/queue')
        return [row[1] for row in value['queue_running'] + value['queue_pending']]

    def started(self):
        path = self.root / 'started.txt'
        return path.read_text().split() if path.exists() else []

    def test_three_videos_are_there_after_two_restarts_and_each_is_made_once(self):
        service = self.start()
        for name in ('one', 'two', 'three'):
            self.ask('/prompt', prompt=graph(name), prompt_id='id-' + name, client_id='page-1', extra_data={})
        sent = ['id-one', 'id-two', 'id-three']
        self.until(lambda: self.started() == ['one'])
        for _ in range(2):
            kept_queue.ask(self.root)
            self.end(service)
            before = len(self.started())
            service = self.start()
            self.assertEqual(self.line(), sent)
            self.assertFalse(kept_queue.asked(kept_queue.folder(self.root / 'output')))
            self.until(lambda: len(self.started()) == before + 1)
        for name in ('one', 'two', 'three'):
            (self.root / ('end-' + name)).touch()
        self.until(lambda: not self.line())
        self.assertEqual(self.started(), ['one', 'one', 'one', 'two', 'three'])
        self.assertEqual({key: row['status']['status_str'] for key, row in self.ask('/history').items()}, dict.fromkeys(sent, 'success'))
        rows = jobs_journal.read(root=self.root / 'output')
        self.assertEqual(sorted((row['id'], row['status']) for row in rows), sorted((key, 'done') for key in sent))
        kept_queue.withdraw(self.root)                  # and after a plain stop nothing comes back
        self.ask('/prompt', prompt=graph('four'), prompt_id='id-four', client_id='page-1', extra_data={})
        self.until(lambda: self.started()[-1:] == ['four'])
        self.end(service)
        self.start()
        self.assertEqual(self.line(), [])

    def test_a_long_video_between_two_others_keeps_its_place(self):
        service = self.start()
        self.ask('/prompt', prompt=graph('one'), prompt_id='id-one', client_id='page-1', extra_data={})
        self.until(lambda: self.started() == ['one'])
        chain = self.ask('/freevideo/chain', node='5', prompt=graph('all'), seconds=20, texts=['part-1', 'part-2'], client_id='page-1',
                         extra_data={}, task=dict(view='create'))['chain']['id']
        self.until(lambda: len(self.line()) == 2)
        self.ask('/prompt', prompt=graph('two'), prompt_id='id-two', client_id='page-1', extra_data={})
        for _ in range(2):
            kept_queue.ask(self.root)
            self.end(service)
            service = self.start()
        self.until(lambda: len(self.line()) == 3)
        line = self.line()
        self.assertEqual((line[0], line[2]), ('id-one', 'id-two'))
        before = len(self.started())
        for name in ('one', 'part-1', 'two', 'part-2'):
            (self.root / ('end-' + name)).touch()
        self.until(lambda: not self.line() and self.ask('/freevideo/chain/' + chain)['chain']['state'] == 'done')
        self.assertEqual(self.started()[before:], ['part-1', 'two', 'part-2'])       # as without a restart: its next part comes after

    def test_of_two_long_videos_the_one_at_work_goes_first(self):
        def chain(*parts):
            return self.ask('/freevideo/chain', node='5', prompt=graph('all'), seconds=20, texts=list(parts), client_id='page-1',
                            extra_data={}, task=dict(view='create'))['chain']['id']
        state = lambda one: self.ask('/freevideo/chain/' + one)['chain']['state']
        service = self.start()
        first = chain('a-1', 'a-2')
        self.until(lambda: self.started() == ['a-1'])
        self.ask('/freevideo/chain/%s/cancel' % first, client_id='page-1')
        self.until(lambda: state(first) == 'cancelled')
        chain('b-1', 'b-2')
        self.until(lambda: self.started() == ['a-1', 'b-1'])
        self.ask('/freevideo/chain/%s/resume' % first, client_id='page-1')      # made earlier, and behind the other one now
        self.until(lambda: state(first) == 'queued')
        for _ in range(2):
            kept_queue.ask(self.root)
            self.end(service)
            before = len(self.started())
            service = self.start()
            self.until(lambda: len(self.started()) > before)
            self.assertEqual((self.started()[before:], state(first)), (['b-1'], 'queued'))

    def test_a_long_video_goes_on_from_its_finished_part_before_those_behind_it(self):
        service = self.start()
        chain = self.ask('/freevideo/chain', node='5', prompt=graph('all'), seconds=20, texts=['part-1', 'part-2'], client_id='page-1',
                         extra_data={}, task=dict(view='create'))['chain']['id']
        (self.root / 'end-part-1').touch()
        self.until(lambda: self.started() == ['part-1', 'part-2'])
        self.ask('/prompt', prompt=graph('one'), prompt_id='id-one', client_id='page-1', extra_data={})
        kept_queue.ask(self.root)
        self.end(service)
        self.start()
        self.until(lambda: len(self.started()) == 3)
        line = self.line()
        self.assertEqual((self.started()[2], len(line), line[-1]), ('part-2', 2, 'id-one'))
        for name in ('part-2', 'one'):
            (self.root / ('end-' + name)).touch()
        self.until(lambda: self.started()[3:] == ['one'] and not self.line())
        self.until(lambda: self.ask('/freevideo/chain/' + chain)['chain']['state'] == 'done')

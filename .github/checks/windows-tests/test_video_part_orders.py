"""The program of another video model waits for its orders on a thread of its own, and what it needs is read only once the first one has come.

On Windows a library that looks at the standard input while a thread waits there waits too, until the next order is written: that order does not
come before the video is done. So the program is started in a way that leaves it its input and lets the libraries look at another."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

from freevideo_engine import comfy_bridge, video_models, video_part

MODEL = dict(id='beside', part='beside', label='Beside')
WORDS = '\u6211\u7684\u7b2c\u4e00\u53e5 caf\xe9'
# Its orders are read the way the real one reads them: by the number of the input, on a thread, which is back there before the work begins.
SERVE = '''import json, os, queue, sys, threading, time
from ownpackage import told

def commands():
    left = b''
    while part := os.read(0, 65536):
        *whole, left = (left + part).split(b'\\n')
        yield from whole

def main():
    orders = queue.Queue()

    def listen():
        for line in commands():
            orders.put(json.loads(line))
        orders.put(dict(do='quit', ended=True))
    threading.Thread(target=listen, daemon=True).start()
    while (order := orders.get())['do'] != 'quit':
        time.sleep(.5)                      # the thread waits for the next order by now
        began = time.monotonic()
        import numpy
        import av
        from PIL import Image
        told.say(order['out'], dict(text=order['text'], sum=int(numpy.arange(5).sum()), seconds=round(time.monotonic() - began, 1), argv=sys.argv[1:], name=__name__))
    told.say(sys.argv[1], dict(quit=True, ended=order.get('ended', False)))

if __name__ == '__main__':
    main()
'''
TOLD = '''import json, os

def say(path, row):
    with open(path + '.part', 'w', encoding='ascii') as file:
        json.dump(row, file)
    os.replace(path + '.part', path)
'''


class Orders(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(held.cleanup)
        self.folder = Path(held.name).resolve()
        self.root = self.folder / 'An installation \xe9'
        self.home = video_models.folder(self.root, MODEL)
        program = self.home / 'program-0123456789ab'
        (program / 'ownpackage').mkdir(parents=True)
        for file, text in (('serve.py', SERVE), ('ownpackage/__init__.py', ''), ('ownpackage/told.py', TOLD)):
            (program / file).write_text(text, encoding='utf-8')
        self.part = video_part.Part()
        self.addCleanup(self.part.quit)

    def begun(self, cured):
        last = str(self.folder / 'last.json')
        environment = comfy_bridge.engine_environment(self.root, comfy_bridge.source_root())
        environment.update(FREEVIDEO_HOME=str(self.root), PYTHONPATH=str(comfy_bridge.source_root()), PYTHONUNBUFFERED='1', PYTHONUTF8='1', PYTHONIOENCODING='utf-8', NO_COLOR='1')
        row = dict(version='1', command=['{python}', '-B', '-u', 'program-0123456789ab/serve.py', last], weights=None)
        with mock.patch.object(video_models, 'part', lambda *_: row), mock.patch.object(comfy_bridge, 'engine_model_root', lambda *_, **__: self.root / 'models'):
            command, cwd, environment = video_part._command(MODEL, self.root, dict(comfy_python=sys.executable), environment)
        if not cured:
            command = [sys.executable, '-B', '-u', str(self.home / 'program-0123456789ab' / 'serve.py'), last]
        self.part.start(MODEL, command, cwd, environment, self.folder / 'logs' / 'video-part.log')
        return last

    def order(self, number, limit):
        """What it answered, or None when it has not within `limit` seconds."""
        out = self.folder / ('said-%d.json' % number)
        self.part.process.stdin.write((json.dumps(dict(do='make', out=str(out), text=WORDS + str(number))) + '\n').encode())
        self.part.process.stdin.flush()
        return self.answer(out, limit)

    def answer(self, out, limit):
        end = time.monotonic() + limit
        while not out.exists() and time.monotonic() < end and self.part.process.poll() is None:
            time.sleep(.05)
        return json.loads(out.read_text(encoding='ascii')) if out.exists() else None

    def test_as_it_was(self):
        self.begun(False)
        answer = self.order(1, 60)
        # Said, not judged.
        print('STARTED WITHOUT MORE', 'it waits: no answer within 60 s' if answer is None else 'it answers: %s' % json.dumps(answer), 'ended: %s' % self.part.process.poll(), flush=True)

    def test_what_it_needs_is_read_while_its_thread_waits_for_the_next_order(self):
        last = self.begun(True)
        log = lambda: self.part.log.read_text(encoding='utf-8', errors='replace')
        for number in (1, 2):
            answer = self.order(number, 90)
            print('STARTED AS FREEVIDEO DOES', number, json.dumps(answer), flush=True)
            self.assertIsNotNone(answer, log())
            self.assertEqual((answer['text'], answer['sum'], answer['argv'], answer['name']), (WORDS + str(number), 10, [last], '__main__'))
        self.part.process.stdin.write(b'{"do": "quit"}\n')
        self.part.process.stdin.flush()
        self.assertEqual(self.answer(Path(last), 30), dict(quit=True, ended=False), log())
        self.assertEqual(self.part.process.wait(30), 0, log())

    def test_it_ends_when_the_one_who_started_it_is_gone(self):
        last = self.begun(True)
        self.assertIsNotNone(self.order(1, 90), self.part.log.read_text(encoding='utf-8', errors='replace'))
        self.part.process.stdin.close()
        self.assertEqual(self.answer(Path(last), 30), dict(quit=True, ended=True))
        self.assertEqual(self.part.process.wait(30), 0)


if __name__ == '__main__':
    unittest.main()

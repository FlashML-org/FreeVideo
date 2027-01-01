"""The program of a video model that is not the engine's own, laid down as an installation has it and started as an installation starts it."""
import importlib.util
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
SERVE = '''import sys
from pathlib import Path
from ownpackage import begin
begin.say(Path(sys.argv[1]))
sys.stdin.readline()
'''
BEGIN = '''import os

def say(path):
    part = path.with_name('part')
    part.write_text(' '.join(sorted(key for key in os.environ if key.startswith('PYTHON'))), encoding='utf-8')
    part.replace(path)
'''

LOOKS = '''import json, os, sys
order = json.loads(os.read(0, 65536).split(b"\\n")[0])
said = dict(argv=sys.argv, name=__name__, file=__file__, path=sys.path, prepared="freevideo_engine" in sys.modules, order=order)
import ownpackage
with open(sys.argv[2] + ".part", "w", encoding="utf-8") as file:
    json.dump(said, file)
os.replace(sys.argv[2] + ".part", sys.argv[2])
os.read(0, 65536)
'''
WAITS = '''import ctypes, json, os, queue, sys, threading, time
orders = queue.Queue()
def listen():
    left = b""
    while part := os.read(0, 65536):
        *whole, left = (left + part).split(b"\\n")
        for line in whole:
            orders.put(json.loads(line))
threading.Thread(target=listen, daemon=True).start()
order = orders.get()
time.sleep(.5)                                  # the thread waits again
kernel32 = ctypes.WinDLL("kernel32")
kernel32.GetStdHandle.restype, kernel32.GetFileType.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
kernel32.GetFileType(kernel32.GetStdHandle(-10))    # what a library asks when it is loaded
os.fstat(0)
try:
    import numpy
except ModuleNotFoundError:
    numpy = None
with open(sys.argv[2] + ".part", "w", encoding="utf-8") as file:
    json.dump(dict(order=order, numpy=numpy is not None), file)
os.replace(sys.argv[2] + ".part", sys.argv[2])
while orders.get()["do"] != "quit":
    pass
'''


class Start(unittest.TestCase):
    def test_a_program_imports_the_package_that_lies_beside_it(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            root = Path(folder).resolve() / 'an installation'
            home, said = video_models.folder(root, MODEL), root / 'said.txt'
            program = home / 'program-0123456789ab'
            (program / 'ownpackage').mkdir(parents=True)
            (program / 'serve.py').write_text(SERVE, encoding='utf-8')
            (program / 'ownpackage' / '__init__.py').write_text('', encoding='utf-8')
            (program / 'ownpackage' / 'begin.py').write_text(BEGIN, encoding='utf-8')
            row = dict(version='1', command=['{python}', '-B', '-u', 'program-0123456789ab/serve.py', str(said)], weights=None)
            environment = comfy_bridge.engine_environment(root, comfy_bridge.source_root())
            self.assertEqual(environment['PYTHONSAFEPATH'], '1')            # the engine's own programs keep it: this is what has to be taken out
            environment['PYTHONPATH'] = str(comfy_bridge.source_root())
            part = video_part.Part()
            self.addCleanup(part.quit)
            with mock.patch.object(video_models, 'part', lambda *_: row), mock.patch.object(comfy_bridge, 'engine_model_root', lambda *_, **__: root / 'models'):
                command, cwd, environment = video_part._command(MODEL, root, dict(comfy_python=sys.executable), environment)
            part.start(MODEL, command, cwd, environment, root / 'logs' / 'video-part.log')
            end = time.monotonic() + 60
            while not said.exists() and part.process.poll() is None and time.monotonic() < end:
                time.sleep(.05)
            self.assertTrue(said.exists(), part.log.read_text(encoding='utf-8', errors='replace'))
            self.assertFalse({'PYTHONPATH', 'PYTHONHOME', 'PYTHONSAFEPATH'} & set(said.read_text(encoding='utf-8').split()))
            part.quit()

    def test_the_folder_of_the_kernels_has_a_plain_name_wherever_it_is_installed(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            for name in ('plain', '\u6211\u7684\u89c6\u9891', 'caf\xe9'):
                root = Path(folder).resolve() / name
                home = video_models.folder(root, MODEL)
                home.mkdir(parents=True)
                environment = comfy_bridge.engine_environment(root, comfy_bridge.source_root())
                inside, beyond = Path(environment['TRITON_CACHE_DIR']), str(Path(folder).resolve() / (name + ' of another') / 'triton')
                self.assertIn(root, inside.parents)
                with mock.patch.object(video_models, 'part', lambda *_: dict(version='1', command=['{python}'], weights=None)), \
                        mock.patch.object(video_part, 'is_windows', lambda: True), \
                        mock.patch.object(comfy_bridge, 'engine_model_root', lambda *_, **__: root / 'models'):
                    _, cwd, given = video_part._command(MODEL, root, dict(comfy_python=sys.executable), dict(environment))
                    _, _, other = video_part._command(MODEL, root, dict(comfy_python=sys.executable), dict(environment, TRITON_CACHE_DIR=beyond))
                self.assertEqual(Path(os.path.normpath(Path(cwd) / given['TRITON_CACHE_DIR'])), inside)     # the same folder
                self.assertEqual(other['TRITON_CACHE_DIR'], beyond)     # not FreeVideo's own folder: left as it is
                if name == 'plain' and str(root).isascii():
                    self.assertEqual(given['TRITON_CACHE_DIR'], str(inside))
                else:
                    self.assertTrue(given['TRITON_CACHE_DIR'].isascii(), given['TRITON_CACHE_DIR'])

    def test_the_files_of_the_model_may_be_anywhere_and_no_way_to_the_kernels_stops_nothing(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            root, beyond = Path(folder).resolve() / '\u6211\u7684\u89c6\u9891', Path(folder).resolve() / '\u53e6\u4e00\u4e2a\u76d8' / '\u6a21\u578b'
            video_models.folder(root, MODEL).mkdir(parents=True)
            environment = comfy_bridge.engine_environment(root, comfy_bridge.source_root())
            row = dict(version='1', command=['{python}', '{weights}'], weights='its files')

            def given():
                with mock.patch.object(video_models, 'part', lambda *_: row), mock.patch.object(video_part, 'is_windows', lambda: True), \
                        mock.patch.object(comfy_bridge, 'engine_model_root', lambda *_, **__: beyond):
                    return video_part._command(MODEL, root, dict(comfy_python=sys.executable), dict(environment))
            command, cwd, sent = given()
            self.assertEqual((command[1], sent['FREEVIDEO_PART_WEIGHTS']), (str(video_models.weights(beyond, MODEL)),) * 2)
            self.assertEqual(cwd, video_models.folder(root, MODEL))         # it starts in the installation, wherever its files are
            self.assertTrue(sent['TRITON_CACHE_DIR'].isascii())
            with mock.patch.object(video_part.os.path, 'relpath', side_effect=ValueError('path is on mount D:, start on mount C:')):
                self.assertEqual(given()[2]['TRITON_CACHE_DIR'], environment['TRITON_CACHE_DIR'])

    def laid(self, root, program, **more):
        """(command, folder, environment) of a program laid down in an installation, as Windows starts it."""
        home = video_models.folder(root, MODEL) / 'program-0123456789ab'
        (home / 'ownpackage').mkdir(parents=True)
        (home / 'serve.py').write_text(program, encoding='utf-8')
        (home / 'ownpackage' / '__init__.py').write_text('', encoding='utf-8')
        row = dict(version='1', command=['{python}', '-B', '-u', 'program-0123456789ab/serve.py', '--said', str(root / 'said.txt')], weights=None)
        environment = dict(comfy_bridge.engine_environment(root, comfy_bridge.source_root()), FREEVIDEO_HOME=str(root))
        with mock.patch.object(video_models, 'part', lambda *_: row), mock.patch.object(video_part, 'is_windows', lambda: True), \
                mock.patch.object(comfy_bridge, 'engine_model_root', lambda *_, **__: root / 'models'):
            return video_part._command(MODEL, root, dict(comfy_python=sys.executable), environment)

    def answer(self, root, program, seconds):
        part, said = video_part.Part(), root / 'said.txt'
        self.addCleanup(part.quit, 1.)
        part.start(MODEL, *self.laid(root, program), root / 'logs' / 'video-part.log')
        part.tell(dict(do='make', id='one'))
        end = time.monotonic() + seconds
        while not said.exists() and part.process.poll() is None and time.monotonic() < end:
            time.sleep(.05)
        printed = part.log.read_text(encoding='utf-8', errors='replace')
        self.assertTrue(said.exists(), 'nothing after %d s: %s' % (seconds, printed))
        self.assertNotIn('Started without its preparation', printed)
        return json.loads(said.read_text(encoding='utf-8')), part

    def test_on_windows_it_begins_as_the_engine_does_and_then_is_the_program(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            root = Path(folder).resolve() / 'an installation'
            found, part = self.answer(root, LOOKS, 60)
            program = video_models.folder(root, MODEL) / 'program-0123456789ab' / 'serve.py'
            self.assertEqual(found['argv'], [str(program), '--said', str(root / 'said.txt')])
            self.assertEqual((found['name'], found['file'], found['path'][0]), ('__main__', str(program), str(program.parent)))
            engine = comfy_bridge.source_root()
            self.assertFalse({str(engine), str(engine / 'freevideo_engine')} & set(found['path']))
            self.assertTrue(found['prepared'])
            self.assertEqual(found['order'], dict(do='make', id='one'))
            part.quit()

    def test_what_is_read_from_number_0_comes_through_the_private_handle(self):
        from freevideo_engine import video_part_start, win32
        ours, theirs = os.pipe()
        other, far = os.pipe()
        self.addCleanup(os.close, other)
        self.addCleanup(os.close, far)
        os.write(theirs, b'an order')
        os.close(theirs)
        os.write(far, b'a file')
        with open(ours, encoding='utf-8') as stream, mock.patch.object(win32, 'private_stdin', lambda: stream), mock.patch.object(os, 'read', os.read):
            video_part_start.own_input()
            self.assertEqual((os.read(0, 100), os.read(0, 100), os.read(other, 100)), (b'an order', b'', b'a file'))

    @unittest.skipUnless(sys.platform == 'win32', 'only Windows holds up libraries while a thread waits at the standard input')
    def test_libraries_load_while_the_program_waits_for_its_next_order(self):
        """As the program of a downloaded model does: a thread waits for orders, and the first order makes it import its libraries."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            found, part = self.answer(Path(folder).resolve() / '\u6211\u7684 \u89c6\u9891', WAITS, 60)
            self.assertEqual(found['order'], dict(do='make', id='one'))
            self.assertEqual(found['numpy'], importlib.util.find_spec('numpy') is not None)
            self.assertTrue(part.alive())
            process = part.process
            part.quit()
            self.assertEqual(process.poll(), 0)     # it heard the word to go



if __name__ == '__main__':
    unittest.main()

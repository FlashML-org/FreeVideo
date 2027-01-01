"""What the program of another video model builds for the card, in an installation whose folder is not written in plain letters.

Triton's own package for Windows is fetched, into that installation, and a program is started as FreeVideo starts one: it asks Triton for its
folder, writes there, reads it again, and builds a small program for a card. No card is needed for that; it is not run on one.
A Windows whose code page is a Chinese one is not at hand: an e with an accent stands for it, which is no UTF-8 in this one's code page either."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from freevideo_engine import comfy_bridge, video_models, video_part

HERE = os.environ.get('FREEVIDEO_TEST_TRITON')      # a folder that has Triton already, on another system
MODEL = dict(id='beside', part='beside', label='Beside')
SERVE = '''import sys
from ownpackage import begin
begin.go(*sys.argv[1:])
'''
BEGIN = '''import json, os, sys

def go(said, packages, cards):
    sys.path += [packages, cards]
    row = dict(code_page=None, given=ascii(os.environ.get('TRITON_CACHE_DIR')))
    try:
        if os.name == 'nt':
            import ctypes
            row['code_page'] = ctypes.windll.kernel32.GetACP()
        from triton import knobs
        from triton.runtime.cache import FileCacheManager
        row['read'] = ascii(knobs.cache.dir)
        kept = FileCacheManager('one').put(b'as written', 'one.bin')
        with open(kept, 'rb') as file:
            row['again'] = file.read() == b'as written'
        row['folder'] = ascii(os.path.abspath(knobs.cache.dir))
        import triton
        from triton.backends.compiler import GPUTarget
        from triton.compiler import ASTSource, compile
        import card
        made = compile(ASTSource(card.rounded, {'x': '*fp32', 'y': '*fp32', 'n': 'i32'}), target=GPUTarget('cuda', 86, 32))
        row['built'] = len(made.asm['cubin'])
    except BaseException as error:
        row['ends'] = type(error).__name__ + ': ' + ascii(str(error))[:300]
    with open(said + '.part', 'w', encoding='ascii') as file:
        json.dump(row, file)
    os.replace(said + '.part', said)
'''
CARD = '''import triton
import triton.language as tl
from triton.language.extra.cuda import libdevice

@triton.jit
def rounded(x, y, n):
    at = tl.program_id(0) * 64 + tl.arange(0, 64)
    tl.store(y + at, libdevice.round(tl.load(x + at, mask=at < n, other=0.)), mask=at < n)
'''


def spelled(name):
    """On Linux the bytes that a Chinese Windows has for the name: no UTF-8 either, and read by the same lines of Triton."""
    return name if os.name == 'nt' else os.fsdecode(name.encode('gb18030'))


@unittest.skipUnless(os.name == 'nt' or HERE, 'Triton for Windows is needed.')
class Kernels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        held = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(held.cleanup)
        cls.folder = Path(held.name).resolve()
        cls.packages = HERE
        if not HERE:
            pinned = re.search(r'(?m)^triton-windows==\S+', (comfy_bridge.source_root() / 'constraints' / 'windows-unified.txt').read_text(encoding='utf-8'))[0]
            cls.packages = str(cls.folder / 'packages \xe9')
            subprocess.run([sys.executable, '-m', 'pip', 'install', '--quiet', '--disable-pip-version-check', '--no-deps', '--only-binary', ':all:',
                            '--target', cls.packages, pinned], check=True, timeout=600)
            print(pinned, flush=True)

    def started(self, name, repaired=True, elsewhere=False):
        root = self.folder / spelled(name)
        home, said = video_models.folder(root, MODEL), self.folder / ('said-%d.json' % time.monotonic_ns())
        if elsewhere:
            import _winapi
            (self.folder / 'moved \xe9').mkdir()
            home.parent.mkdir(parents=True)
            _winapi.CreateJunction(str(self.folder / 'moved \xe9'), str(home))
        program = home / 'program-0123456789ab'
        (program / 'ownpackage').mkdir(parents=True, exist_ok=True)
        for file, text in (('serve.py', SERVE), ('ownpackage/__init__.py', ''), ('ownpackage/begin.py', BEGIN)):
            (program / file).write_text(text, encoding='utf-8')
        cards = program if os.name == 'nt' else self.folder         # Triton wants the name of this file as words, which those bytes are not
        (cards / 'card.py').write_text(CARD, encoding='utf-8')
        row = dict(version='1', command=['{python}', '-B', '-u', 'program-0123456789ab/serve.py', str(said), self.packages, str(cards)], weights=None)
        environment = comfy_bridge.engine_environment(root, comfy_bridge.source_root())
        environment.update(FREEVIDEO_HOME=str(root), PYTHONPATH=str(comfy_bridge.source_root()), PYTHONUNBUFFERED='1', PYTHONUTF8='1', PYTHONIOENCODING='utf-8', NO_COLOR='1')
        whole = environment['TRITON_CACHE_DIR']
        part = video_part.Part()
        self.addCleanup(part.quit)
        with mock.patch.object(video_models, 'part', lambda *_: row), mock.patch.object(video_part, 'is_windows', lambda: True), \
                mock.patch.object(comfy_bridge, 'engine_model_root', lambda *_, **__: root / 'models'):
            command, cwd, given = video_part._command(MODEL, root, dict(comfy_python=sys.executable), environment)
        if not repaired:
            given = dict(given, TRITON_CACHE_DIR=whole)
        part.start(MODEL, command, cwd, given, self.folder / 'logs' / 'video-part.log')
        end = time.monotonic() + 120
        while not said.exists() and part.process.poll() is None and time.monotonic() < end:
            time.sleep(.05)
        self.assertTrue(said.exists(), part.log.read_text(encoding='utf-8', errors='replace'))
        answer = json.loads(said.read_text(encoding='ascii'))
        part.quit()
        print('AS GIVEN NOW' if repaired else 'WITH THE WHOLE PATH', ascii(name), '(moved)' if elsewhere else '', json.dumps(answer), flush=True)
        return answer, root / 'kernel-cache' / 'triton'

    def built(self, answer, kernels):
        self.assertNotIn('ends', answer)
        self.assertTrue(answer['again'])
        self.assertGreater(answer['built'], 1000)
        self.assertTrue((kernels / 'one' / 'one.bin').is_file(), 'it is the folder that the engine uses too')

    def test_letters_of_this_code_page(self):
        self.started('My films \xe9', repaired=False)           # said, not judged: what it was like
        self.built(*self.started('My films \xe9'))

    def test_letters_this_code_page_does_not_have(self):
        self.started('\u6211\u7684 \u89c6\u9891', repaired=False)
        self.built(*self.started('\u6211\u7684 \u89c6\u9891'))

    @unittest.skipUnless(os.name == 'nt', 'A junction is needed.')
    def test_the_folder_of_the_model_lies_elsewhere(self):
        self.built(*self.started('Here \xe9', elsewhere=True))


if __name__ == '__main__':
    unittest.main()

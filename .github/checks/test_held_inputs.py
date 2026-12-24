"""Windows: the saved inputs of earlier videos are used, replaced and cleared while another program has one of their files open.

A file held as test_held_works.py holds it; a pass always means that Windows really kept it in place.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from freevideo_engine.input_cache import InputCache

HOLD = "import sys, time\nstream = open(sys.argv[1], 'rb')\nstream.read(1)\nprint('open', flush=True)\ntime.sleep(float(sys.argv[2]))\nstream.close()\ntime.sleep(60)\n"
DONE = dict(success=True)


class HeldInputs(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.cache = InputCache(dict(model='a'), root=self.root / 'input-cache')

    def made(self, name, data):
        path = self.root / name
        path.write_bytes(data)
        return path

    def used(self, key, number, cache=None):
        """The bytes a new video would get for this input; None when it would make them again."""
        to = self.root / ('used-%s.pt' % number)
        return to.read_bytes() if (cache or self.cache).get(key, to) else None

    def hold(self, path, seconds=60):
        other = subprocess.Popen([sys.executable, '-I', '-c', HOLD, str(path), str(seconds)], stdout=subprocess.PIPE, text=True)

        def let_go():
            other.kill()
            other.wait()
            other.stdout.close()
        self.addCleanup(let_go)
        self.assertEqual(other.stdout.readline().strip(), 'open')
        with self.assertRaises(OSError, msg='this system does not keep an open file in place'):
            path.rename(path.with_name('moved'))
        return let_go

    def test_an_input_is_used_and_saved_again_while_its_files_are_held(self):
        self.assertTrue(self.cache.put('boat', self.made('one.pt', b'first'), DONE))
        payload = next(self.cache.root.glob('*.pt'))
        let_go = self.hold(payload)
        self.assertEqual(self.used('boat', 1), b'first')
        self.assertTrue(self.cache.put('boat', self.made('same.pt', b'first'), DONE))       # the same again
        self.assertTrue(self.cache.put('boat', self.made('two.pt', b'second'), DONE))       # and another one in its place
        self.assertEqual(self.used('boat', 2), b'second')
        let_go()
        self.hold(self.cache.receipt('boat'), 1)                                            # as a scanner does for a moment
        self.assertTrue(self.cache.put('boat', self.made('three.pt', b'third'), DONE))
        self.assertEqual(self.used('boat', 3), b'third')
        self.assertEqual([path.name for path in self.root.rglob('*.partial')], [])

    def test_clearing_stops_at_a_held_file_and_loses_nothing_that_is_named(self):
        for number, name in enumerate(('one', 'two', 'three')):
            self.assertTrue(self.cache.put(name, self.made(name + '.pt', name.encode() * 100), DONE))
            os.utime(self.cache.receipt(name), (1_000_000 + number,) * 2)
        let_go = self.hold(self.cache.receipt('one'))
        self.cache.prune(max_bytes=600)                         # one and two would go
        self.assertIn('pruning skipped', self.cache.note)
        self.assertEqual([self.used(name, name) for name in ('one', 'two', 'three')], [b'one' * 100, b'two' * 100, b'three' * 100])
        for number, name in enumerate(('one', 'two', 'three')):
            os.utime(self.cache.receipt(name), (1_000_000 + number,) * 2)
        let_go()
        self.cache.prune(max_bytes=600)
        self.assertEqual([self.used(name, name + ' later') for name in ('one', 'two', 'three')], [None, None, b'three' * 100])

    def test_a_deep_folder_of_an_installation_takes_them_too(self):
        """As deep as Windows takes it from every program: 259 characters."""
        at = lambda folder: InputCache(dict(model='a'), root=self.root / 'FreeVideo 视频' / folder / 'input-cache')
        cache = at('d' * (255 - len(str(at('').receipt('boat')))))
        self.assertTrue(cache.put('boat', self.made('one.pt', b'first'), DONE))
        self.assertTrue(250 < len(str(cache.receipt('boat'))) < 260)
        print('  longest path: %d' % max(len(str(path)) for path in cache.root.iterdir()), flush=True)
        self.assertEqual(self.used('boat', 'deep', cache), b'first')
        self.assertEqual(json.loads(cache.receipt('boat').read_text(encoding='utf-8'))['bytes'], 5)


if __name__ == '__main__':
    unittest.main()
